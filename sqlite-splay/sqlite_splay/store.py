"""A content-addressed object store backed by the local filesystem.

This stands in for a real object store (S3, etc.). Layout::

    store/
      manifests/
        <full_file_sha256>.json
      chunks/
        ab/
          cd/
            abcdef...        # file name is the full sha256, contents are raw bytes

Chunks are addressed purely by the sha256 of their bytes, so writing a chunk
that already exists is a no-op -- this is where cross-version dedupe happens.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class WriteResult:
    sha256: str
    length: int
    newly_written: bool


class ObjectStore:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.chunks_dir = self.root / "chunks"
        self.manifests_dir = self.root / "manifests"

    def init(self) -> None:
        self.chunks_dir.mkdir(parents=True, exist_ok=True)
        self.manifests_dir.mkdir(parents=True, exist_ok=True)

    def _chunk_path(self, digest: str) -> Path:
        # Fan out on the first two byte-pairs to avoid huge flat directories.
        return self.chunks_dir / digest[0:2] / digest[2:4] / digest

    def has_chunk(self, digest: str) -> bool:
        return self._chunk_path(digest).exists()

    def put_chunk(self, data: bytes) -> WriteResult:
        digest = sha256_hex(data)
        path = self._chunk_path(digest)
        if path.exists():
            return WriteResult(digest, len(data), newly_written=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write atomically so a partial chunk can never satisfy has_chunk().
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return WriteResult(digest, len(data), newly_written=True)

    def get_chunk(self, digest: str) -> bytes:
        path = self._chunk_path(digest)
        if not path.exists():
            raise FileNotFoundError(f"missing chunk {digest} in store {self.root}")
        return path.read_bytes()

    def chunk_size_on_disk(self, digest: str) -> int:
        return self._chunk_path(digest).stat().st_size

    def put_manifest(self, manifest: dict) -> Path:
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        path = self.manifests_dir / f"{manifest['full_file_sha256']}.json"
        path.write_text(json.dumps(manifest, indent=2) + "\n")
        return path

    def iter_chunk_digests(self):
        if not self.chunks_dir.exists():
            return
        for path in self.chunks_dir.rglob("*"):
            if path.is_file() and not path.name.endswith(".tmp"):
                yield path.name

    def total_chunk_bytes(self) -> int:
        return sum(
            self._chunk_path(d).stat().st_size for d in self.iter_chunk_digests()
        )

    @staticmethod
    def root_for_manifest(manifest_path: str | os.PathLike) -> Path:
        """Given .../store/manifests/x.json return .../store."""
        return Path(manifest_path).resolve().parent.parent
