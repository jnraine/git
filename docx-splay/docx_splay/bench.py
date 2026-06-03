"""Benchmark the docx-delta-splay codec against baselines.

Storage models compared, for N versions of an edited document:

  * whole-file       : every .docx stored verbatim (naive)
  * parts-dedup      : break ZIP open, store uncompressed parts content-addressed
                       + lzma, NO cross-version delta (isolates dedupe+compress)
  * parts-delta      : the full scheme -- uncompressed parts, delta vs previous
                       version, then lzma (this prototype)
  * git-docx         : commit each .docx (binary zip) and repack -- git deltas the
                       already-compressed container (expected: poor, avalanche)
  * git-unzipped     : unzip each version into a tree, commit, repack -- git deltas
                       the raw XML (expected: good, like our scheme)

It also verifies every version reconstructs byte-identically.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from . import codec
from .store import ObjectStore, compress_sequence, sha256_hex
from .workload import generate


def _dir_pack_bytes(repo: Path) -> int:
    pd = repo / ".git" / "objects" / "pack"
    return sum(p.stat().st_size for p in pd.glob("*.pack")) if pd.exists() else 0


def _git_baseline(versions, tmp: Path, unzip: bool, label: str) -> int:
    if shutil.which("git") is None:
        return -1
    repo = tmp / f"git_{label}"
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    env = dict(os.environ, GIT_DIR=str(repo / ".git"), GIT_WORK_TREE=str(repo),
               HOME=str(tmp), GIT_AUTHOR_NAME="b", GIT_AUTHOR_EMAIL="b@e",
               GIT_COMMITTER_NAME="b", GIT_COMMITTER_EMAIL="b@e")

    def git(*a):
        r = subprocess.run(["git", *a], cwd=repo, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if r.returncode:
            raise RuntimeError(f"git {' '.join(a)}: {r.stdout} {r.stderr}")

    git("init", "-q")
    git("config", "gc.auto", "0")
    for i, v in enumerate(versions):
        if unzip:
            target = repo / "doc"
            if target.exists():
                shutil.rmtree(target)
            with zipfile.ZipFile(v) as zf:
                zf.extractall(target)
        else:
            shutil.copy(v, repo / "doc.docx")
        for p in repo.rglob("*"):
            if p.is_file():
                os.utime(p, (1_700_000_000 + i, 1_700_000_000 + i))
        git("add", "-A")
        git("commit", "-q", "-m", v.name)
    git("repack", "-adf", "--depth=50", "--window=250")
    return _dir_pack_bytes(repo)


def _pack_run(versions, store_dir: Path, use_delta: bool):
    store = ObjectStore(store_dir).load()
    packer = codec.Packer(store, use_delta=use_delta)
    manifests, per_version_new, mode_tally = [], [], {}
    t0 = time.perf_counter()
    for v in versions:
        st = packer.pack_file(v)
        manifests.append(st.manifest)
        per_version_new.append(st.new_bytes)
        for k, c in st.mode_counts.items():
            mode_tally[k] = mode_tally.get(k, 0) + c
    pack_ms = (time.perf_counter() - t0) * 1000
    store.save()

    # Manifests are near-identical version to version -> store them as a
    # delta+lzma chain rather than fat raw JSON.
    manifest_blobs = [json.dumps(m, separators=(",", ":"), sort_keys=True).encode()
                      for m in manifests]
    manifest_bytes = compress_sequence(manifest_blobs)
    # Verify byte-identity from a cold store.
    cold = ObjectStore(store_dir).load()
    all_ok = all(codec.unpack(m, cold) == v.read_bytes()
                 for m, v in zip(manifests, versions))
    return {
        "store_bytes": store.total_bytes(),
        "manifest_bytes": manifest_bytes,
        "total_bytes": store.total_bytes() + manifest_bytes,
        "per_version_new": per_version_new,
        "mode_tally": mode_tally,
        "all_identical": all_ok,
        "pack_ms": round(pack_ms, 1),
    }


def run(workdir, n_versions: int = 12) -> dict:
    work = Path(workdir)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    print(f"generating {n_versions} docx versions ...")
    versions = generate(work / "data", n_versions=n_versions)
    whole_file = sum(v.stat().st_size for v in versions)

    print("packing (parts-delta) ...")
    delta = _pack_run(versions, work / "store_delta", use_delta=True)
    print("packing (parts-dedup, no delta) ...")
    dedup = _pack_run(versions, work / "store_dedup", use_delta=False)
    print("git baseline (binary docx) ...")
    git_docx = _git_baseline(versions, work, unzip=False, label="docx")
    print("git baseline (unzipped tree) ...")
    git_unzip = _git_baseline(versions, work, unzip=True, label="unzip")

    summary = {
        "n_versions": n_versions,
        "whole_file": whole_file,
        "parts_dedup": dedup["total_bytes"],
        "parts_delta": delta["total_bytes"],
        "git_docx": git_docx,
        "git_unzipped": git_unzip,
        "delta_identical": delta["all_identical"],
        "dedup_identical": dedup["all_identical"],
        "mode_tally": delta["mode_tally"],
        "per_version_new_delta": delta["per_version_new"],
        "manifest_bytes_delta": delta["manifest_bytes"],
        "pack_ms": delta["pack_ms"],
    }
    report = _report(summary)
    (work / "REPORT.md").write_text(report)
    print("\n" + report)
    return summary


def _h(n) -> str:
    if n is None or n < 0:
        return "n/a"
    n = float(n)
    for u in ("B", "KB", "MB"):
        if abs(n) < 1024:
            return f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}GB"


def _report(s: dict) -> str:
    wf = s["whole_file"]
    def ratio(x):
        return f"{wf / x:.1f}x" if x and x > 0 else "n/a"
    out = io.StringIO()
    out.write("# docx-delta-splay — Benchmark Report\n\n")
    out.write(f"{s['n_versions']} versions of an edited document.\n\n")
    out.write("## Correctness\n\n")
    ok = s["delta_identical"] and s["dedup_identical"]
    out.write(f"Byte-identical reconstruction (cold store): "
              f"**{'PASS' if ok else 'FAIL'}** for all versions, both modes.\n")
    out.write(f"Deflate handling across all entries: {s['mode_tally']} "
              "(`deflate` = reproduced & decomposed; `rawblob` = kept verbatim).\n\n")
    out.write("## Storage after all versions\n\n")
    out.write("| model | total | vs whole-file |\n|---|--:|--:|\n")
    out.write(f"| whole-file (verbatim) | {_h(wf)} | 1.0x |\n")
    out.write(f"| git on binary .docx | {_h(s['git_docx'])} | {ratio(s['git_docx'])} |\n")
    out.write(f"| parts-dedup + lzma (no delta) | {_h(s['parts_dedup'])} | {ratio(s['parts_dedup'])} |\n")
    out.write(f"| **parts-delta + lzma (this scheme)** | **{_h(s['parts_delta'])}** | **{ratio(s['parts_delta'])}** |\n")
    out.write(f"| git on unzipped tree | {_h(s['git_unzipped'])} | {ratio(s['git_unzipped'])} |\n\n")
    out.write(f"Manifest overhead (parts-delta): {_h(s['manifest_bytes_delta'])}. "
              f"Pack time: {s['pack_ms']} ms.\n\n")
    out.write("New stored bytes per version (parts-delta), v1..vN:\n\n")
    out.write("`" + ", ".join(_h(b) for b in s["per_version_new_delta"]) + "`\n")
    return out.getvalue()
