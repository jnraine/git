# sqlite-splay

A prototype **storage-level codec** that splits a SQLite database file into
page-aligned, content-addressed chunks so that successive versions of a
changing database can be stored with cross-version deduplication — while still
reconstructing the *byte-identical* original file.

This is **not** a new SQLite format. The logical file stays `app.db`; only its
physical representation in an object store changes.

> Scope follows the design brief in `DESIGN.md` (pasted task). It favours
> clarity over production hardening. Pure Python 3, **zero dependencies**
> (stdlib `sqlite3`, `hashlib`, `zlib`, `json`).

## Quick start

```bash
# Phase 1 — exact pack / unpack / verify
./sqlite-splay pack app.db --out store/ --chunk-pages 64
./sqlite-splay unpack store/manifests/<sha>.json --out restored.db
./sqlite-splay verify app.db --chunk-pages 64      # byte-identity + integrity_check

# Phase 2 — version dedupe
./sqlite-splay diff-stats old.db new.db --chunk-pages 64

# Phase 4 — read-path simulation
./sqlite-splay ranges store/manifests/<sha>.json --offset 10000000 --length 65536

# Phase 3 — generate workloads + benchmark all chunk sizes -> CSV + REPORT.md
./sqlite-splay bench --workdir tmp/ --versions 10
```

Run the tests:

```bash
python3 tests/test_codec.py
```

## How it works

A SQLite file is a sequence of fixed-size pages (page size read from header
bytes 16–17). We cut it into chunks of `page_size × pages_per_chunk` bytes (the
last chunk may be shorter), hash each chunk with SHA-256, and store it once,
addressed by hash:

```
store/
  manifests/<full_file_sha256>.json   # ordered chunk list (the recipe)
  chunks/ab/cd/abcdef...              # raw chunk bytes, deduped by content
```

Reconstruction = concatenate the manifest's chunks in order. Because chunks are
addressed by content, a chunk that is byte-identical across versions is stored
**once**. Re-packing an unchanged file adds zero new chunks.

### Module map

| File | Responsibility |
|---|---|
| `sqlite_splay/sqlite_header.py` | The *only* SQLite knowledge: header detection + page-size rules. |
| `sqlite_splay/store.py` | Content-addressed object store on the local filesystem. |
| `sqlite_splay/codec.py` | `pack` / `unpack` / `ranges` core. |
| `sqlite_splay/integrity.py` | `PRAGMA integrity_check` via stdlib `sqlite3`. |
| `sqlite_splay/workloads.py` | Generates append/update/indexed/blob/vacuum/WAL test databases. |
| `sqlite_splay/bench.py` | Packs every version × chunk size, emits CSV + Markdown. |
| `sqlite_splay/cli.py` | Argument parsing / command dispatch. |

### SQLite detection rules (from the brief)

- File must start with `SQLite format 3\0` — otherwise fail unless `--force`.
- Page-size field value `1` means 65536; otherwise a big-endian 16-bit int.
- Page size must be a power of two in `[512, 65536]`.
- File size must be a multiple of page size unless `--allow-unaligned`.

## What the benchmark measures

For each workload and chunk size (1 / 16 / 64 / 256 pages) it packs every
version into a fresh store and records, per version: file size, chunk count,
new chunks, new bytes, cumulative unique bytes, dedupe ratio, manifest size,
and pack/unpack/integrity timings (`results.csv`). It compares four storage
models:

- **whole-file** — store every version verbatim (naive baseline)
- **splay-raw** — page-splay chunks, uncompressed (this prototype)
- **splay-zlib** — the same unique chunks, each zlib-compressed (follow-up idea)
- **git-pack** — all versions committed to a git repo and repacked: git's
  delta + zlib compression, i.e. *"the things git uses"*, as a strong baseline.

See `FINDINGS.md` for the quantitative conclusions and answers to the brief's
open questions.
