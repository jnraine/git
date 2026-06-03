"""Content-addressed store with delta chains and lzma compression.

Objects are addressed by the sha256 of their *uncompressed* content, so an
identical part across versions is stored once. An object is persisted either as:

  * raw   -> lzma(content)
  * delta -> lzma(diff(base_content, content)), plus a pointer to base's sha256

Resolving an object walks the delta chain back to a raw base. This is the
"break into uncompressed parts -> delta across versions -> compress" pipeline.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
from pathlib import Path

from . import delta


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Headerless LZMA2: avoids the ~60-byte .xz container per object, which matters
# a lot when storing many small per-version deltas.
_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME}]


def _xz(data: bytes) -> bytes:
    return lzma.compress(data, format=lzma.FORMAT_RAW, filters=_FILTERS)


def _unxz(data: bytes) -> bytes:
    return lzma.decompress(data, format=lzma.FORMAT_RAW, filters=_FILTERS)


def compress_sequence(items: list[bytes]) -> int:
    """Total bytes to store a sequence as a delta+rawlzma chain.

    Used to size the per-version manifests, which are near-identical between
    versions and so delta extremely well. Returns only the size (accounting).
    """
    from . import delta
    total = 0
    prev = None
    for content in items:
        raw = _xz(content)
        if prev is not None:
            dblob = _xz(delta.diff(prev, content))
            total += min(len(raw), len(dblob))
        else:
            total += len(raw)
        prev = content
    return total


class ObjectStore:
    def __init__(self, root):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.index_path = self.root / "index.json"
        self.index = {}      # sha -> {"kind": "raw"|"delta", "base": sha?}
        self._cache = {}     # sha -> bytes (resolved content, for the session)

    def load(self):
        self.objects.mkdir(parents=True, exist_ok=True)
        if self.index_path.exists():
            self.index = json.loads(self.index_path.read_text())
        return self

    def save(self):
        self.index_path.write_text(json.dumps(self.index))

    def _path(self, sha: str) -> Path:
        return self.objects / sha[:2] / sha

    def has(self, sha: str) -> bool:
        return sha in self.index

    def stored_size(self, sha: str) -> int:
        return self._path(sha).stat().st_size

    def _write(self, sha: str, blob: bytes, meta: dict) -> bool:
        if sha in self.index:
            return False
        p = self._path(sha)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
        self.index[sha] = meta
        return True

    def put(self, content: bytes, base_sha: str | None = None,
            base_content: bytes | None = None) -> tuple[str, int]:
        """Store content; returns (sha, new_bytes_written_to_disk).

        If base_sha/base_content are given and yield a smaller object than the
        raw form, the content is stored as a delta against that base.
        """
        sha = sha256_hex(content)
        self._cache[sha] = content
        if sha in self.index:
            return sha, 0  # exact dedupe

        raw_blob = _xz(content)
        if base_sha is not None and base_content is not None:
            d = delta.diff(base_content, content)
            delta_blob = _xz(d)
            if len(delta_blob) < len(raw_blob):
                self._write(sha, delta_blob, {"kind": "delta", "base": base_sha})
                return sha, len(delta_blob)
        self._write(sha, raw_blob, {"kind": "raw"})
        return sha, len(raw_blob)

    def get(self, sha: str) -> bytes:
        if sha in self._cache:
            return self._cache[sha]
        meta = self.index[sha]
        blob = self._path(sha).read_bytes()
        if meta["kind"] == "raw":
            content = _unxz(blob)
        else:
            base = self.get(meta["base"])
            content = delta.apply(base, _unxz(blob))
        if sha256_hex(content) != sha:
            raise ValueError(f"object {sha} failed integrity check")
        self._cache[sha] = content
        return content

    def total_bytes(self) -> int:
        total = 0
        for sha in self.index:
            total += self._path(sha).stat().st_size
        return total
