"""Command-line interface for sqlite-splay.

    sqlite-splay pack input.db --out store/ [--chunk-pages N] [--force]
    sqlite-splay unpack store/manifests/<hash>.json --out restored.db
    sqlite-splay verify input.db [--chunk-pages N]
    sqlite-splay diff-stats old.db new.db [--chunk-pages N]
    sqlite-splay ranges manifest.json --offset N --length N
    sqlite-splay bench --workdir tmp/ [--versions N]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import codec, integrity
from .store import ObjectStore


def _print(obj):
    print(json.dumps(obj, indent=2))


def cmd_pack(args) -> int:
    stats = codec.pack(args.input, args.out, pages_per_chunk=args.chunk_pages,
                       force=args.force, allow_unaligned=args.allow_unaligned)
    _print({
        "page_size": stats.page_size,
        "pages_per_chunk": stats.pages_per_chunk,
        "chunk_size": stats.chunk_size,
        "file_size": stats.file_size,
        "chunk_count": stats.chunk_count,
        "new_chunks": stats.new_chunks,
        "new_bytes": stats.new_bytes,
        "manifest_size": stats.manifest_size,
        "full_file_sha256": stats.full_file_sha256,
        "has_sqlite_header": stats.has_magic,
        "manifest_path": stats.manifest_path,
    })
    return 0


def cmd_unpack(args) -> int:
    digest = codec.unpack(args.manifest, args.out, store_dir=args.store)
    _print({"out": str(args.out), "sha256": digest, "status": "ok"})
    return 0


def cmd_verify(args) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        store_dir = Path(tmp) / "store"
        stats = codec.pack(args.input, store_dir, pages_per_chunk=args.chunk_pages,
                           force=args.force)
        out = Path(tmp) / "restored.db"
        digest = codec.unpack(stats.manifest_path, out, store_dir=store_dir)
        identical = out.read_bytes() == Path(args.input).read_bytes()
        ok, integ = integrity.integrity_check(out) if stats.has_magic else (True, "skipped")
    result = {
        "input": args.input,
        "byte_identical": identical,
        "sha256_match": digest == stats.full_file_sha256,
        "integrity_check": integ,
        "integrity_ok": ok,
        "chunk_count": stats.chunk_count,
    }
    _print(result)
    return 0 if (identical and ok) else 1


def cmd_diff_stats(args) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        store_dir = Path(tmp) / "store"
        old = codec.pack(args.old, store_dir, pages_per_chunk=args.chunk_pages)
        new = codec.pack(args.new, store_dir, pages_per_chunk=args.chunk_pages)
        store = ObjectStore(store_dir)
        unique_bytes = store.total_chunk_bytes()
    whole_file_cost = old.file_size + new.file_size
    _print({
        "chunk_pages": args.chunk_pages,
        "chunk_size": new.chunk_size,
        "old": {"file_size": old.file_size, "chunk_count": old.chunk_count},
        "new": {"file_size": new.file_size, "chunk_count": new.chunk_count},
        "new_chunks_vs_old": new.new_chunks,
        "bytes_new_vs_previous_version": new.new_bytes,
        "new_frac_of_file": round(new.new_bytes / new.file_size, 4) if new.file_size else 0,
        "whole_file_cost_both": whole_file_cost,
        "unique_bytes_total": unique_bytes,
        "dedupe_ratio": round(whole_file_cost / unique_bytes, 3) if unique_bytes else 0,
    })
    return 0


def cmd_ranges(args) -> int:
    r = codec.ranges(args.manifest, args.offset, args.length)
    _print({
        "offset": r.offset,
        "length": r.length,
        "requested_bytes": r.requested_bytes,
        "fetched_bytes": r.fetched_bytes,
        "overfetch_bytes": r.overfetch_bytes,
        "overfetch_ratio": round(r.fetched_bytes / r.requested_bytes, 3) if r.requested_bytes else 0,
        "chunk_count": len(r.chunks),
        "chunks": r.chunks,
    })
    return 0


def cmd_bench(args) -> int:
    from . import bench
    result = bench.run(args.workdir, n_versions=args.versions)
    print(f"\nCSV report:      {result['csv']}")
    print(f"Markdown report: {result['report']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sqlite-splay", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("pack", help="split a SQLite file into content-addressed chunks")
    sp.add_argument("input")
    sp.add_argument("--out", required=True, help="object store directory")
    sp.add_argument("--chunk-pages", type=int, default=64, dest="chunk_pages")
    sp.add_argument("--force", action="store_true", help="proceed even without SQLite header")
    sp.add_argument("--allow-unaligned", action="store_true",
                    help="allow file size that is not a multiple of page size")
    sp.set_defaults(func=cmd_pack)

    su = sub.add_parser("unpack", help="reconstruct a file from a manifest")
    su.add_argument("manifest")
    su.add_argument("--out", required=True)
    su.add_argument("--store", default=None, help="store root (default: inferred from manifest path)")
    su.set_defaults(func=cmd_unpack)

    sv = sub.add_parser("verify", help="pack then unpack and confirm byte-identity + integrity")
    sv.add_argument("input")
    sv.add_argument("--chunk-pages", type=int, default=64, dest="chunk_pages")
    sv.add_argument("--force", action="store_true")
    sv.set_defaults(func=cmd_verify)

    sd = sub.add_parser("diff-stats", help="dedupe stats between two versions")
    sd.add_argument("old")
    sd.add_argument("new")
    sd.add_argument("--chunk-pages", type=int, default=64, dest="chunk_pages")
    sd.set_defaults(func=cmd_diff_stats)

    sr = sub.add_parser("ranges", help="which chunks serve a byte range (read-path sim)")
    sr.add_argument("manifest")
    sr.add_argument("--offset", type=int, required=True)
    sr.add_argument("--length", type=int, required=True)
    sr.set_defaults(func=cmd_ranges)

    sb = sub.add_parser("bench", help="generate workloads and benchmark all chunk sizes")
    sb.add_argument("--workdir", required=True)
    sb.add_argument("--versions", type=int, default=10)
    sb.set_defaults(func=cmd_bench)

    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (codec.sqlite_header.HeaderError, ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
