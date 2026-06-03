"""The page-splay codec: pack / unpack / verify / ranges.

A SQLite file is split into page-group-aligned chunks of ``page_size *
pages_per_chunk`` bytes (the final chunk may be shorter). Each chunk is stored
content-addressed; the manifest records the ordered list so concatenation
rebuilds the byte-exact original.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import sqlite_header
from .store import ObjectStore, sha256_hex

MANIFEST_KIND = "sqlite-page-splay-v1"


@dataclass
class PackStats:
    page_size: int
    pages_per_chunk: int
    chunk_size: int
    file_size: int
    chunk_count: int
    new_chunks: int  # chunks not already present in the store
    new_bytes: int  # bytes of those new chunks
    manifest_size: int
    full_file_sha256: str
    has_magic: bool
    manifest_path: str
    # Filled in by higher-level callers that track cumulative store state.
    unique_chunk_count: int = 0
    total_unique_bytes: int = 0
    dedupe_ratio: float = 0.0


def build_manifest(data: bytes, page_size: int, pages_per_chunk: int) -> dict:
    chunk_size = page_size * pages_per_chunk
    chunks = []
    offset = 0
    index = 0
    while offset < len(data):
        piece = data[offset : offset + chunk_size]
        chunks.append(
            {
                "index": index,
                "offset": offset,
                "length": len(piece),
                "sha256": sha256_hex(piece),
            }
        )
        offset += len(piece)
        index += 1
    return {
        "kind": MANIFEST_KIND,
        "source_file_size": len(data),
        "page_size": page_size,
        "pages_per_chunk": pages_per_chunk,
        "chunk_size": chunk_size,
        "full_file_sha256": sha256_hex(data),
        "chunks": chunks,
    }


def pack(
    input_path: str | os.PathLike,
    store_dir: str | os.PathLike,
    pages_per_chunk: int = 64,
    force: bool = False,
    allow_unaligned: bool = False,
) -> PackStats:
    data = Path(input_path).read_bytes()
    info = sqlite_header.inspect(data, force=force)
    page_size = info.page_size

    if data and len(data) % page_size != 0 and not (allow_unaligned or force):
        raise ValueError(
            f"file size {len(data)} is not a multiple of page size {page_size}; "
            "pass allow_unaligned=True to test malformed files"
        )

    manifest = build_manifest(data, page_size, pages_per_chunk)

    store = ObjectStore(store_dir)
    store.init()

    new_chunks = 0
    new_bytes = 0
    for chunk in manifest["chunks"]:
        piece = data[chunk["offset"] : chunk["offset"] + chunk["length"]]
        result = store.put_chunk(piece)
        if result.newly_written:
            new_chunks += 1
            new_bytes += result.length

    manifest_path = store.put_manifest(manifest)
    manifest_size = manifest_path.stat().st_size

    return PackStats(
        page_size=page_size,
        pages_per_chunk=pages_per_chunk,
        chunk_size=manifest["chunk_size"],
        file_size=len(data),
        chunk_count=len(manifest["chunks"]),
        new_chunks=new_chunks,
        new_bytes=new_bytes,
        manifest_size=manifest_size,
        full_file_sha256=manifest["full_file_sha256"],
        has_magic=info.has_magic,
        manifest_path=str(manifest_path),
    )


def unpack(
    manifest_path: str | os.PathLike,
    out_path: str | os.PathLike,
    store_dir: str | os.PathLike | None = None,
    verify_chunks: bool = True,
) -> str:
    """Reconstruct the original file. Returns the sha256 of the output."""
    manifest = json.loads(Path(manifest_path).read_text())
    if manifest.get("kind") != MANIFEST_KIND:
        raise ValueError(f"unexpected manifest kind {manifest.get('kind')!r}")

    root = Path(store_dir) if store_dir else ObjectStore.root_for_manifest(manifest_path)
    store = ObjectStore(root)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as fh:
        for chunk in manifest["chunks"]:
            data = store.get_chunk(chunk["sha256"])
            if verify_chunks and sha256_hex(data) != chunk["sha256"]:
                raise ValueError(f"chunk {chunk['sha256']} failed hash check")
            if len(data) != chunk["length"]:
                raise ValueError(
                    f"chunk {chunk['index']} length {len(data)} != "
                    f"manifest {chunk['length']}"
                )
            fh.write(data)

    digest = sha256_hex(out_path.read_bytes())
    if digest != manifest["full_file_sha256"]:
        raise ValueError(
            f"reconstructed sha256 {digest} != manifest "
            f"{manifest['full_file_sha256']}"
        )
    return digest


@dataclass
class RangeResult:
    offset: int
    length: int
    requested_bytes: int
    fetched_bytes: int  # total bytes of all touched chunks
    overfetch_bytes: int
    chunks: list = field(default_factory=list)


def ranges(manifest_path: str | os.PathLike, offset: int, length: int) -> RangeResult:
    """Which chunks must be fetched to serve a byte range [offset, offset+length)?

    Models object-store-backed range reads: a read of N bytes may have to pull
    whole chunks, so we report the resulting overfetch.
    """
    manifest = json.loads(Path(manifest_path).read_text())
    file_size = manifest["source_file_size"]
    start = max(0, offset)
    end = min(file_size, offset + length)
    requested = max(0, end - start)

    touched = []
    fetched = 0
    for chunk in manifest["chunks"]:
        c_start = chunk["offset"]
        c_end = chunk["offset"] + chunk["length"]
        if c_start < end and c_end > start:  # overlaps the request
            touched.append(
                {
                    "index": chunk["index"],
                    "sha256": chunk["sha256"],
                    "chunk_offset": c_start,
                    "chunk_length": chunk["length"],
                    "used_from": max(c_start, start) - c_start,
                    "used_to": min(c_end, end) - c_start,
                }
            )
            fetched += chunk["length"]

    return RangeResult(
        offset=offset,
        length=length,
        requested_bytes=requested,
        fetched_bytes=fetched,
        overfetch_bytes=fetched - requested,
        chunks=touched,
    )
