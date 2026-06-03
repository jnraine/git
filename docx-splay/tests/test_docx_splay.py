"""Tests for docx-splay. Run: python3 tests/test_docx_splay.py"""

from __future__ import annotations

import io
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docx_splay import codec, delta, zipmodel
from docx_splay.store import ObjectStore, sha256_hex
from docx_splay.workload import generate, make_version


def test_delta_roundtrip():
    base = b"the quick brown fox jumps over the lazy dog " * 50
    target = base[:300] + b"INSERTED-NEW-CONTENT" + base[300:] + b" and a tail edit"
    d = delta.diff(base, target)
    assert delta.apply(base, d) == target
    assert len(d) < len(target)  # delta should be smaller than re-storing


def test_versions_byte_identical_cold_store():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        versions = generate(tmp / "data", n_versions=8)
        store = ObjectStore(tmp / "s").load()
        packer = codec.Packer(store)
        manifests = [packer.pack_file(v).manifest for v in versions]
        store.save()
        cold = ObjectStore(tmp / "s").load()  # fresh: resolve from disk
        for v, m in zip(versions, manifests):
            assert codec.unpack(m, cold) == v.read_bytes()


def test_stored_and_deflate_modes_present():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        data = make_version(1, ["<w:p/>"], __import__("random").Random(1))
        store = ObjectStore(tmp / "s").load()
        stats = codec.Packer(store).pack_bytes(data)
        assert stats.mode_counts.get("deflate", 0) >= 1
        assert stats.mode_counts.get("stored", 0) >= 1  # the PNG


def test_unreproducible_deflate_falls_back_but_stays_exact():
    """A deflate stream our zlib grid can't reproduce must still round-trip."""
    payload = b"abcabcabc" * 400
    # Z_RLE strategy is deliberately NOT in the matcher's grid.
    co = zlib.compressobj(6, zlib.DEFLATED, -15, 8, zlib.Z_RLE)
    exotic = co.compress(payload) + co.flush()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("plain.txt", b"hello world")  # normal, reproducible
        # Inject a member with the exotic deflate stream by hand.
        zi = zipfile.ZipInfo("exotic.bin")
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.compress_size = len(exotic)
        zi.file_size = len(payload)
        zi.CRC = zlib.crc32(payload)
        with zf.open(zi, "w") as _:
            pass  # placeholder; we rebuild below for byte control

    # Simpler: just verify the planner falls back for the exotic stream.
    model_data = buf.getvalue()
    # Confirm our matcher cannot reproduce the exotic stream...
    assert zipmodel._reproduce_deflate(payload, exotic) is None
    # ...and that a rawblob plan rebuilds it exactly.
    plan = zipmodel._plan_data(zipmodel.METHOD_DEFLATE, exotic)
    assert plan.mode == "rawblob"
    assert zipmodel.redeflate(plan) == exotic


def test_cli_pack_unpack_incremental_delta(tmp_path=None):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        versions = generate(tmp / "data", n_versions=4)
        store_dir = tmp / "store"
        first_new = codec.pack_one(versions[0], store_dir).new_bytes
        later_new = codec.pack_one(versions[1], store_dir).new_bytes
        # Second version should add far fewer bytes (delta vs persisted heads).
        assert later_new < first_new / 2
        # And unpack each manifest to byte-identical bytes.
        for v in versions[:2]:
            sha = sha256_hex(v.read_bytes())
            out = tmp / f"r_{v.name}"
            codec.unpack_one(store_dir / "manifests" / f"{sha}.json", store_dir, out)
            assert out.read_bytes() == v.read_bytes()


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\n{len(fns)} tests passed")


if __name__ == "__main__":
    _run_all()
