# Design Brief: SQLite Page-Splay Storage Codec

## Goal

Assess whether SQLite database files can be stored more efficiently in an
external object store by splitting them into page-aligned (or
page-group-aligned) content-addressed chunks, while still reconstructing the
exact original SQLite file.

Questions to answer:

1. Can we reconstruct a bit-identical SQLite file from a manifest plus chunks?
2. How much dedupe do we get across versions of a changing SQLite database?
3. What chunk size best trades dedupe vs object count vs manifest size vs read
   complexity?
4. Is this viable as a storage-level codec behind a normal file abstraction?

This is **not** a new visible SQLite format. The logical file stays `app.db`;
only the physical storage representation changes.

## Storage model

- **Manifest** (`store/manifests/<full_file_sha256>.json`): records page size,
  pages-per-chunk, chunk size, full-file sha256, and the ordered list of chunks
  (`index`, `offset`, `length`, `sha256`). The last chunk may be shorter.
- **Chunks** (`store/chunks/ab/cd/<sha256>`): the raw byte range from the
  original DB file, addressed by content hash. Not compressed in this prototype.

Reconstruction = concatenate the manifest's chunks in order.

## SQLite detection rules

- File must start with `SQLite format 3\0`; otherwise fail unless `--force`.
- Page-size field (header bytes 16–17): value `1` ⇒ 65536, else big-endian u16.
- Page size must be a power of two in `[512, 65536]`.
- File size must be a multiple of page size unless intentionally testing
  malformed files (`--allow-unaligned`).

## Chunking

`chunk_size = page_size × pages_per_chunk`. Test points: 1, 16, 64, 256 pages.

## Exact-reconstruction requirement

For every packed DB: `unpack` then confirm the output is byte-identical to the
input (sha256 + `cmp`) and `PRAGMA integrity_check` returns `ok`.

## Workloads

A) append-only rows · B) random updates · C) indexed updates · D) BLOB-heavy ·
E) VACUUM/REINDEX (worst case) · F) WAL-mode (direct vs checkpointed snapshot).

## Implementation phases

1. Exact pack / unpack / verify.
2. Multi-version dedupe stats.
3. Workload generator + CSV/Markdown benchmark report.
4. Read-path simulation (`ranges`): which chunks serve a byte range + overfetch.

## Non-goals

No understanding of SQL/tables/b-trees; no logical row diffing; no live writes
against the splayed form; no remote range-read optimization; no FUSE; no live
WAL state as the primary format.

---

See `README.md` for usage and `FINDINGS.md` for quantitative results and the
answers to the open questions above.
