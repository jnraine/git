# docx-splay

A prototype storage codec for **versioned `.docx` files** that stores changing
documents compactly while reconstructing every version **byte-for-byte**.

A `.docx` is a ZIP of mostly-XML parts. Storing each version whole — or naively
committing the binary to git — barely dedupes, because a tiny text edit changes
the whole DEFLATE stream (the "avalanche" effect). The scheme here implements
the idea directly:

1. **Break apart** the ZIP and recover each member's *uncompressed* bytes.
2. **Delta** each member against the same member in the previous version.
3. **Compress** the deltas (LZMA).

…while capturing enough of the ZIP structure (and a way to reproduce each
DEFLATE stream) to rebuild the original archive **exactly**.

Pure Python 3, **zero dependencies** (stdlib `zipfile`, `zlib`, `lzma`).

## Quick start

```bash
./docx-splay pack doc_v1.docx --out store/      # then v2, v3, ... (deltas across versions)
./docx-splay pack doc_v2.docx --out store/
./docx-splay unpack store/manifests/<sha>.json --out restored.docx
./docx-splay verify doc_v2.docx                 # pack+unpack in-memory, assert byte-identical
./docx-splay bench --workdir tmp/ --versions 12 # generate versions + compare vs baselines

python3 tests/test_docx_splay.py
```

## Why byte-identity is the hard part

You cannot just unzip and re-zip: a fresh ZIP differs in compressor output,
metadata ordering and extra fields. So `zipmodel.py` slices the file into
**verbatim segments** and transforms only the per-member file data:

```
[prefix] [entry_0] [entry_1] ... [central directory + EOCD]   (verbatim)
entry := [local header (verbatim)] [file data] [descriptor (verbatim)]
```

For each DEFLATE member we decompress to raw bytes **and** search a small grid
of zlib parameters `(level, memLevel, strategy)` for one that reproduces the
*exact* original compressed stream. If found, we store the raw (delta-friendly)
content and re-deflate on demand. If not found, we keep the compressed bytes
verbatim (`rawblob`) — still byte-exact, just not delta-friendly. Pack always
self-checks that the model rebuilds the input before storing.

| File | Responsibility |
|---|---|
| `docx_splay/zipmodel.py` | Byte-exact ZIP parse/rebuild + deflate reproduce-or-fallback. |
| `docx_splay/delta.py` | Copy/insert binary delta (VCDIFF-lite). |
| `docx_splay/store.py` | Content-addressed store: delta chains + headerless LZMA. |
| `docx_splay/codec.py` | `Packer` (cross-version delta) / `unpack`. |
| `docx_splay/workload.py` | Generates edited OOXML document versions. |
| `docx_splay/bench.py` | Benchmark vs whole-file, parts-dedup, and two git baselines. |

See `FINDINGS.md` for quantitative results, the deflate-reproducibility caveat,
and how this compares to just using git.
