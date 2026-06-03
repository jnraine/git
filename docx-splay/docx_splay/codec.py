"""Pack a .docx version into the delta store; unpack back to byte-identical bytes.

A :class:`Packer` keeps the previous version's uncompressed content per archive
member, so each new version's parts are deltad against the matching part of the
prior version -- the whole point of the scheme.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import zipmodel
from .store import ObjectStore, sha256_hex

MANIFEST_KIND = "docx-delta-splay-v1"


@dataclass
class PackStats:
    file_size: int
    entry_count: int
    new_bytes: int
    mode_counts: dict = field(default_factory=dict)
    full_sha256: str = ""
    manifest: dict = field(default_factory=dict)


class Packer:
    def __init__(self, store: ObjectStore, use_delta: bool = True):
        self.store = store
        self.use_delta = use_delta
        self.prev: dict[str, tuple[str, bytes]] = {}  # name -> (sha, content)

    def _put_opt(self, blob: bytes) -> str | None:
        if blob == b"":
            return None
        sha, nb = self.store.put(blob)
        self._last_new += nb
        return sha

    def pack_bytes(self, data: bytes) -> PackStats:
        self._last_new = 0
        model = zipmodel.parse(data)  # raises on unsupported layout
        full = sha256_hex(data)

        prefix_sha = self._put_opt(model.prefix)
        mode_counts: dict[str, int] = {}
        entries = []
        for e in model.entries:
            mode_counts[e.plan.mode] = mode_counts.get(e.plan.mode, 0) + 1
            lh_sha, nb = self.store.put(e.local_header)
            self._last_new += nb
            dd_sha = self._put_opt(e.descriptor)

            content = e.plan.content
            base = self.prev.get(e.name) if self.use_delta else None
            if base is not None:
                csha, nb = self.store.put(content, base_sha=base[0], base_content=base[1])
            else:
                csha, nb = self.store.put(content)
            self._last_new += nb
            self.prev[e.name] = (csha, content)

            entries.append({
                "name": e.name,
                "mode": e.plan.mode,
                "params": list(e.plan.params) if e.plan.params else None,
                "lh": lh_sha,
                "dd": dd_sha,
                "content": csha,
            })

        trailer_sha, nb = self.store.put(model.trailer)
        self._last_new += nb

        manifest = {
            "kind": MANIFEST_KIND,
            "full_sha256": full,
            "file_size": len(data),
            "prefix": prefix_sha,
            "entries": entries,
            "trailer": trailer_sha,
        }
        return PackStats(len(data), len(model.entries), self._last_new,
                         mode_counts, full, manifest)

    def pack_file(self, path) -> PackStats:
        return self.pack_bytes(Path(path).read_bytes())


def unpack(manifest: dict, store: ObjectStore) -> bytes:
    if manifest.get("kind") != MANIFEST_KIND:
        raise ValueError(f"unexpected manifest kind {manifest.get('kind')!r}")

    def get_opt(sha):
        return store.get(sha) if sha else b""

    entries = []
    for es in manifest["entries"]:
        plan = zipmodel.DataPlan(
            mode=es["mode"],
            content=store.get(es["content"]),
            params=tuple(es["params"]) if es["params"] else None,
        )
        entries.append(zipmodel.Entry(es["name"], get_opt(es["lh"]),
                                       get_opt(es["dd"]), plan))
    model = zipmodel.ZipModel(get_opt(manifest["prefix"]), entries,
                              store.get(manifest["trailer"]))
    out = zipmodel.rebuild(model)
    if sha256_hex(out) != manifest["full_sha256"]:
        raise ValueError("reconstructed docx sha256 != manifest")
    return out


def pack_one(path, store_dir, use_delta: bool = True) -> PackStats:
    """Pack a single docx, deltaing against the previously packed version.

    A ``heads.json`` records the latest content sha per archive member so that
    successive CLI invocations delta across versions (like committing a series).
    """
    store_dir = Path(store_dir)
    store = ObjectStore(store_dir).load()
    heads_path = store_dir / "heads.json"
    heads = json.loads(heads_path.read_text()) if heads_path.exists() else {}

    packer = Packer(store, use_delta=use_delta)
    if use_delta:
        for name, sha in heads.items():
            if store.has(sha):
                packer.prev[name] = (sha, store.get(sha))

    stats = packer.pack_file(path)

    manifests = store_dir / "manifests"
    manifests.mkdir(parents=True, exist_ok=True)
    (manifests / f"{stats.full_sha256}.json").write_text(json.dumps(stats.manifest, indent=2))
    heads_path.write_text(json.dumps({n: sha for n, (sha, _) in packer.prev.items()}))
    store.save()
    return stats


def unpack_one(manifest_path, store_dir, out_path) -> str:
    store = ObjectStore(store_dir).load()
    manifest = json.loads(Path(manifest_path).read_text())
    data = unpack(manifest, store)
    Path(out_path).write_bytes(data)
    return sha256_hex(data)
