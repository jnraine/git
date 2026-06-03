"""Tests for the sqlite-splay codec. Run with: python -m pytest, or directly:

    python tests/test_codec.py
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlite_splay import codec, integrity
from sqlite_splay import sqlite_header as H


def _make_db(path: Path, rows: int, page_size: int = 4096) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA page_size={page_size}")
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, p TEXT)")
    conn.executemany("INSERT INTO t(id,p) VALUES(?,?)",
                     [(i, "payload " * 10) for i in range(rows)])
    conn.commit()
    conn.close()


def test_page_size_rules():
    hdr = bytearray(H.SQLITE_MAGIC + b"\x00" * 84)
    hdr[16:18] = (1).to_bytes(2, "big")
    assert H.read_page_size(bytes(hdr)) == 65536  # field value 1 -> 65536
    hdr[16:18] = (4096).to_bytes(2, "big")
    assert H.read_page_size(bytes(hdr)) == 4096
    for bad in (4097, 256, 131072):
        hdr[16:18] = (bad & 0xFFFF).to_bytes(2, "big")
        try:
            H.read_page_size(bytes(hdr))
            assert False, f"expected rejection for {bad}"
        except H.HeaderError:
            pass


def test_missing_header_requires_force():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        junk = tmp / "junk.bin"
        junk.write_bytes(b"definitely not sqlite" * 200)
        try:
            codec.pack(junk, tmp / "s1", pages_per_chunk=4)
            assert False, "expected HeaderError"
        except H.HeaderError:
            pass
        stats = codec.pack(junk, tmp / "s2", pages_per_chunk=4, force=True)
        assert not stats.has_magic
        out = tmp / "r.bin"
        codec.unpack(stats.manifest_path, out, store_dir=tmp / "s2")
        assert out.read_bytes() == junk.read_bytes()


def test_unaligned_requires_flag():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db = bytearray(H.SQLITE_MAGIC + b"\x00" * 84)
        db[16:18] = (4096).to_bytes(2, "big")
        f = tmp / "u.db"
        f.write_bytes(bytes(db) + b"\x00" * 100)  # not a page multiple
        try:
            codec.pack(f, tmp / "s1", pages_per_chunk=4)
            assert False, "expected ValueError"
        except ValueError:
            pass
        codec.pack(f, tmp / "s2", pages_per_chunk=4, allow_unaligned=True)


def test_roundtrip_and_integrity():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for ps in (4096, 65536):
            db = tmp / f"db{ps}.db"
            _make_db(db, rows=3000, page_size=ps)
            for cp in (1, 16, 64):
                store = tmp / f"store_{ps}_{cp}"
                stats = codec.pack(db, store, pages_per_chunk=cp)
                assert stats.page_size == ps
                out = tmp / f"r_{ps}_{cp}.db"
                digest = codec.unpack(stats.manifest_path, out, store_dir=store)
                assert out.read_bytes() == db.read_bytes(), "byte-identical"
                assert digest == stats.full_file_sha256
                ok, msg = integrity.integrity_check(out)
                assert ok, f"integrity: {msg}"


def test_dedupe_across_identical_versions():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db = tmp / "d.db"
        _make_db(db, rows=5000)
        store = tmp / "store"
        first = codec.pack(db, store, pages_per_chunk=16)
        second = codec.pack(db, store, pages_per_chunk=16)  # same bytes again
        assert first.new_chunks > 0
        assert second.new_chunks == 0, "identical re-pack must add no new chunks"
        assert second.new_bytes == 0


def test_ranges_overfetch():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db = tmp / "d.db"
        _make_db(db, rows=8000)
        store = tmp / "store"
        stats = codec.pack(db, store, pages_per_chunk=64)
        r = codec.ranges(stats.manifest_path, offset=300_000, length=4096)
        assert r.requested_bytes == 4096
        assert r.fetched_bytes >= r.requested_bytes
        assert r.overfetch_bytes == r.fetched_bytes - r.requested_bytes
        assert len(r.chunks) >= 1


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\n{len(fns)} tests passed")


if __name__ == "__main__":
    _run_all()
