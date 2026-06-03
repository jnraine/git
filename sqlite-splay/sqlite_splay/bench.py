"""Benchmark: pack every version of every workload at several chunk sizes.

For each (workload, chunk_pages) we use a fresh object store and pack versions
in order, tracking cumulative unique storage. We compare four storage models:

  * whole-file        store every version verbatim (the naive baseline)
  * splay-raw         page-splay chunks, no compression (this prototype)
  * splay-zlib        page-splay chunks, each compressed with zlib (follow-up)
  * git-pack          all versions in a git repo, repacked (delta + zlib)

git is the strongest baseline because it does cross-object delta compression --
exactly "the things git uses". It answers: does page alignment buy us anything
that a general-purpose content store doesn't already get for free?
"""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
import time
import zlib
from dataclasses import asdict
from pathlib import Path

from . import codec, integrity
from .store import ObjectStore
from .workloads import generate_all

CHUNK_PAGES = [1, 16, 64, 256]


def _zlib_unique_bytes(store: ObjectStore) -> int:
    total = 0
    for digest in store.iter_chunk_digests():
        total += len(zlib.compress(store.get_chunk(digest), 6))
    return total


def _git_baseline(versions, tmp: Path) -> dict:
    """Store each version as a commit, repack, and measure the pack size."""
    if shutil.which("git") is None:
        return {}
    repo = tmp / "gitrepo"
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    env = {
        "GIT_DIR": str(repo / ".git"),
        "GIT_WORK_TREE": str(repo),
        "GIT_AUTHOR_NAME": "bench",
        "GIT_AUTHOR_EMAIL": "bench@example.com",
        "GIT_COMMITTER_NAME": "bench",
        "GIT_COMMITTER_EMAIL": "bench@example.com",
        "HOME": str(tmp),
        "PATH": __import__("os").environ.get("PATH", ""),
    }

    def git(*args):
        proc = subprocess.run(["git", *args], cwd=repo, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed ({proc.returncode}): "
                f"{proc.stdout.strip()} {proc.stderr.strip()}"
            )

    git("init", "-q")
    git("config", "gc.auto", "0")
    for i, v in enumerate(versions):
        dst = repo / "app.db"
        shutil.copy(v, dst)  # copy, not copy2: do NOT preserve source mtime
        # Give each version a distinct, increasing mtime so git's stat cache
        # never mistakes a same-size new version for an unchanged file.
        import os
        os.utime(dst, (1_700_000_000 + i, 1_700_000_000 + i))
        git("add", "app.db")
        git("commit", "-q", "-m", v.name)
    # Aggressive repack so blobs are delta-compressed against each other.
    git("repack", "-adf", "--depth=50", "--window=250")
    pack_bytes = sum(p.stat().st_size for p in (repo / ".git" / "objects" / "pack").glob("*.pack"))
    return {"git_pack_bytes": pack_bytes}


def _pack_versions(versions, store_dir: Path, chunk_pages: int, force=False, allow_unaligned=False):
    """Pack an ordered list of versions into one store, yielding per-version rows."""
    store = ObjectStore(store_dir)
    cumulative_full = 0
    cumulative_unique = 0
    rows = []
    for i, version in enumerate(versions, start=1):
        t0 = time.perf_counter()
        stats = codec.pack(version, store_dir, pages_per_chunk=chunk_pages,
                           force=force, allow_unaligned=allow_unaligned)
        pack_ms = (time.perf_counter() - t0) * 1000

        cumulative_full += stats.file_size
        cumulative_unique += stats.new_bytes

        out = store_dir.parent / f"_restore_{version.stem}.db"
        t1 = time.perf_counter()
        codec.unpack(stats.manifest_path, out, store_dir=store_dir)
        unpack_ms = (time.perf_counter() - t1) * 1000

        t2 = time.perf_counter()
        ok, integ = integrity.integrity_check(out)
        integrity_ms = (time.perf_counter() - t2) * 1000
        identical = out.read_bytes() == Path(version).read_bytes()
        out.unlink(missing_ok=True)

        rows.append({
            "version": version.stem,
            "page_size": stats.page_size,
            "chunk_pages": chunk_pages,
            "chunk_size": stats.chunk_size,
            "file_size": stats.file_size,
            "chunk_count": stats.chunk_count,
            "new_chunks": stats.new_chunks,
            "new_bytes": stats.new_bytes,
            "total_unique_bytes": cumulative_unique,
            "whole_file_cum_bytes": cumulative_full,
            "dedupe_ratio": round(cumulative_full / cumulative_unique, 3) if cumulative_unique else 0,
            "new_frac_of_file": round(stats.new_bytes / stats.file_size, 4) if stats.file_size else 0,
            "manifest_size": stats.manifest_size,
            "pack_ms": round(pack_ms, 1),
            "unpack_ms": round(unpack_ms, 1),
            "integrity_ms": round(integrity_ms, 1),
            "byte_identical": identical,
            "integrity_ok": ok,
        })
    return store, rows


def run(workdir: str, n_versions: int = 10) -> dict:
    work = Path(workdir)
    stores = work / "stores"
    if stores.exists():
        shutil.rmtree(stores)
    stores.mkdir(parents=True, exist_ok=True)

    print(f"generating workloads in {work} ...")
    wl = generate_all(work / "data", n_versions)

    all_rows = []
    git_rows = []
    summary = []

    # Standard versioned workloads.
    standard = {k: v for k, v in wl.items() if k != "wal"}
    for name, workload in standard.items():
        git_info = _git_baseline(workload.versions, work)
        if git_info:
            git_rows.append({"workload": name, **git_info})
        for cp in CHUNK_PAGES:
            store_dir = stores / f"{name}_cp{cp}" / "store"
            store, rows = _pack_versions(workload.versions, store_dir, cp)
            for r in rows:
                r["workload"] = name
            all_rows.extend(rows)

            last = rows[-1]
            zlib_bytes = _zlib_unique_bytes(store)
            summary.append({
                "workload": name,
                "chunk_pages": cp,
                "chunk_size": last["chunk_size"],
                "versions": len(rows),
                "final_file_size": last["file_size"],
                "whole_file_cum_bytes": last["whole_file_cum_bytes"],
                "splay_raw_bytes": last["total_unique_bytes"],
                "splay_zlib_bytes": zlib_bytes,
                "git_pack_bytes": git_info.get("git_pack_bytes", ""),
                "total_objects": sum(1 for _ in store.iter_chunk_digests()),
                "dedupe_ratio": last["dedupe_ratio"],
                "all_identical": all(r["byte_identical"] for r in rows),
                "all_integrity_ok": all(r["integrity_ok"] for r in rows),
            })
            print(f"  {name:16s} cp={cp:3d}  raw={last['total_unique_bytes']:>10d}  "
                  f"zlib={zlib_bytes:>10d}  git={git_info.get('git_pack_bytes','?'):>10}  "
                  f"objs={summary[-1]['total_objects']:>5d}  dedupe={last['dedupe_ratio']}")

    # WAL workload: dirty vs clean snapshot, packed at the recommended 64 pages.
    wal = wl["wal"]
    wal_report = {"wal_bytes_at_dirty_copy": wal["wal_bytes_at_dirty_copy"]}
    for label, path in (("dirty", wal["dirty"]), ("clean", wal["clean"])):
        store_dir = stores / f"wal_{label}" / "store"
        try:
            stats = codec.pack(path, store_dir, pages_per_chunk=64)
            out = store_dir.parent / "restore.db"
            codec.unpack(stats.manifest_path, out, store_dir=store_dir)
            ok, integ = integrity.integrity_check(out)
            # How many rows does the *packed* (main-file-only) snapshot contain?
            import sqlite3
            cn = sqlite3.connect(f"file:{out.resolve()}?mode=ro&immutable=1", uri=True)
            n = cn.execute("SELECT count(*) FROM events").fetchone()[0]
            cn.close()
            out.unlink(missing_ok=True)
            wal_report[label] = {"file_size": stats.file_size, "integrity_ok": ok,
                                  "rows_visible": n}
        except Exception as e:  # pragma: no cover - defensive
            wal_report[label] = {"error": str(e)}

    # Write CSV + report.
    csv_path = work / "results.csv"
    with open(csv_path, "w", newline="") as fh:
        fields = ["workload", "version", "page_size", "chunk_pages", "chunk_size",
                  "file_size", "chunk_count", "new_chunks", "new_bytes",
                  "total_unique_bytes", "whole_file_cum_bytes", "dedupe_ratio",
                  "new_frac_of_file", "manifest_size", "pack_ms", "unpack_ms",
                  "integrity_ms", "byte_identical", "integrity_ok"]
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in all_rows:
            w.writerow({k: r[k] for k in fields})

    report = _markdown_report(summary, git_rows, wal_report, all_rows, n_versions)
    report_path = work / "REPORT.md"
    report_path.write_text(report)

    return {"csv": str(csv_path), "report": str(report_path),
            "summary": summary, "wal": wal_report}


def _human(n) -> str:
    if n == "" or n is None:
        return "n/a"
    n = float(n)
    for unit in ["B", "KB", "MB", "GB"]:
        if abs(n) < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def _markdown_report(summary, git_rows, wal_report, all_rows, n_versions) -> str:
    out = io.StringIO()
    out.write("# SQLite Page-Splay Codec — Benchmark Report\n\n")
    out.write(f"Generated with {n_versions} versions per standard workload, "
              "page size 4096.\n\n")

    out.write("## Correctness\n\n")
    bad = [r for r in all_rows if not (r["byte_identical"] and r["integrity_ok"])]
    total = len(all_rows)
    if not bad:
        out.write(f"All **{total}** (workload × chunk-size × version) packs reconstructed "
                  "**byte-identically** and passed `PRAGMA integrity_check`.\n\n")
    else:
        out.write(f"**{len(bad)} of {total} packs FAILED** reconstruction or integrity:\n\n")
        for r in bad[:20]:
            out.write(f"- {r['workload']} {r['version']} cp={r['chunk_pages']}: "
                      f"identical={r['byte_identical']} integrity_ok={r['integrity_ok']}\n")
        out.write("\n")

    out.write("## Storage cost after all versions\n\n")
    out.write("`whole-file` = every version stored verbatim. `splay-raw` = page-splay "
              "unique chunks (this prototype). `splay-zlib` = same chunks, zlib'd. "
              "`git-pack` = all versions in a repacked git repo (delta+zlib).\n\n")
    out.write("| workload | chunk_pages | chunk_size | objects | whole-file | splay-raw | splay-zlib | git-pack | dedupe× |\n")
    out.write("|---|--:|--:|--:|--:|--:|--:|--:|--:|\n")
    for s in summary:
        out.write(f"| {s['workload']} | {s['chunk_pages']} | {_human(s['chunk_size'])} | "
                  f"{s['total_objects']} | {_human(s['whole_file_cum_bytes'])} | "
                  f"{_human(s['splay_raw_bytes'])} | {_human(s['splay_zlib_bytes'])} | "
                  f"{_human(s['git_pack_bytes'])} | {s['dedupe_ratio']} |\n")
    out.write("\n")

    out.write("## WAL-mode finding\n\n")
    out.write(f"At the moment of the 'dirty' copy the -wal sidecar held "
              f"**{_human(wal_report['wal_bytes_at_dirty_copy'])}** of uncheckpointed data.\n\n")
    for label in ("dirty", "clean"):
        info = wal_report.get(label, {})
        if "rows_visible" in info:
            out.write(f"- **{label}** snapshot: {info['rows_visible']} rows visible, "
                      f"integrity_ok={info['integrity_ok']}, size={_human(info['file_size'])}\n")
    out.write("\nThe `clean` (checkpointed) snapshot sees all rows; the `dirty` copy of the "
              "main file alone is missing the uncheckpointed rows. **A stable snapshot is "
              "required** — never pack a live WAL database's main file in isolation.\n\n")

    out.write("## Reading the results\n\n")
    out.write("- **Append / localized updates**: new bytes per version should be a small "
              "fraction of the file → high dedupe, especially at small chunk sizes.\n")
    out.write("- **VACUUM/REINDEX**: relocates most pages → dedupe collapses (this is the "
              "intended worst case, and it shows up as low dedupe rather than a hidden failure).\n")
    out.write("- **1-page chunks** maximise dedupe but explode object count; **64–256 pages** "
              "trade a little dedupe for far fewer objects.\n\n")

    out.write("See `results.csv` for the full per-version table.\n")
    return out.getvalue()
