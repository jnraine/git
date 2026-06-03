"""Command-line interface for docx-splay.

    docx-splay pack file.docx --out store/ [--no-delta]
    docx-splay unpack store/manifests/<sha>.json --out restored.docx --store store/
    docx-splay verify file.docx
    docx-splay bench --workdir tmp/ [--versions N]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import codec
from .store import ObjectStore, sha256_hex


def _print(obj):
    print(json.dumps(obj, indent=2))


def cmd_pack(args) -> int:
    stats = codec.pack_one(args.input, args.out, use_delta=not args.no_delta)
    _print({
        "file_size": stats.file_size,
        "entry_count": stats.entry_count,
        "new_bytes_stored": stats.new_bytes,
        "deflate_plan": stats.mode_counts,
        "full_sha256": stats.full_sha256,
        "manifest": str(Path(args.out) / "manifests" / f"{stats.full_sha256}.json"),
    })
    return 0


def cmd_unpack(args) -> int:
    store_dir = args.store or Path(args.manifest).resolve().parent.parent
    digest = codec.unpack_one(args.manifest, store_dir, args.out)
    _print({"out": args.out, "sha256": digest, "status": "ok"})
    return 0


def cmd_verify(args) -> int:
    data = Path(args.input).read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        store = ObjectStore(tmp).load()
        stats = codec.Packer(store).pack_bytes(data)
        out = codec.unpack(stats.manifest, store)
    identical = out == data
    _print({
        "input": args.input,
        "byte_identical": identical,
        "sha256_match": sha256_hex(out) == stats.full_sha256,
        "entry_count": stats.entry_count,
        "deflate_plan": stats.mode_counts,
    })
    return 0 if identical else 1


def cmd_bench(args) -> int:
    from . import bench
    bench.run(args.workdir, n_versions=args.versions)
    print(f"\nReport: {Path(args.workdir) / 'REPORT.md'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="docx-splay", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("pack", help="decompose a docx and store deltad parts")
    sp.add_argument("input")
    sp.add_argument("--out", required=True, help="store directory")
    sp.add_argument("--no-delta", action="store_true", help="dedupe+compress only, no cross-version delta")
    sp.set_defaults(func=cmd_pack)

    su = sub.add_parser("unpack", help="reconstruct a byte-identical docx from a manifest")
    su.add_argument("manifest")
    su.add_argument("--out", required=True)
    su.add_argument("--store", default=None)
    su.set_defaults(func=cmd_unpack)

    sv = sub.add_parser("verify", help="pack+unpack in-memory and confirm byte-identity")
    sv.add_argument("input")
    sv.set_defaults(func=cmd_verify)

    sb = sub.add_parser("bench", help="generate docx versions and benchmark vs baselines")
    sb.add_argument("--workdir", required=True)
    sb.add_argument("--versions", type=int, default=12)
    sb.set_defaults(func=cmd_bench)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
