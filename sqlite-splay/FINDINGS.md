# Findings: SQLite Page-Splay Storage Codec

Quantitative results from this prototype. Numbers come from
`./sqlite-splay bench --workdir tmp/ --versions 10` (page size 4096; 10 versions
per standard workload; one repacked git repo per workload as the delta baseline).
Databases here are a few MB — small in absolute terms, but they already span
hundreds–thousands of pages, which is what matters for chunk-locality behaviour.
The full per-version table is in `results.csv`; the auto-generated summary is in
the benchmark's `REPORT.md`.

## TL;DR

1. **Exact reconstruction works, every time.** All **172** (workload × chunk-size
   × version) packs reconstructed **byte-identically** and passed
   `PRAGMA integrity_check`. ✅ (viability criteria 1 & 2)
2. **Page-splay dedupe is real but fragile.** It is strong for append-heavy and
   spatially-localized change, and collapses to ~1× the moment changes are
   scattered across the file or the file is rewritten (VACUUM/REINDEX).
3. **It only beats whole-file storage at small chunk sizes.** At 256 KB–1 MB
   chunks, dedupe is weak for everything except pure append.
4. **General-purpose delta compression (git) beats page-splay across the board**,
   often by 3–15×, because it is not constrained to page boundaries. This is the
   most important result for "how well can we compress a SQLite database."

## Storage cost after 10 versions (cumulative unique bytes)

| workload | whole-file | splay-raw best | splay-zlib best | **git-pack** |
|---|--:|--:|--:|--:|
| append          | 20.4 MB | 2.8 MB (cp=1) | 0.59 MB (cp=1)  | **0.43 MB** |
| random_update   | 28.1 MB | 15.5 MB (cp=1)| 3.2 MB (cp=1)   | **1.0 MB**  |
| indexed_update  | 63.8 MB | 34.8 MB (cp=1)| 6.6 MB (cp=1)   | **2.0 MB**  |
| blob (random)   | 37.3 MB | 6.5 MB (cp=1) | 5.4 MB (cp=1)   | **5.2 MB**  |
| vacuum/reindex  | 8.0 MB  | 7.7 MB (cp=1) | 1.4 MB (cp=1)   | **1.0 MB**  |

"best" = the chunk size that minimized storage, which was always 1 page.
Larger chunks were strictly worse for dedupe (see next section).

## Dedupe vs chunk size

`dedupe×` = (sum of all version sizes) ÷ (unique bytes stored).

| workload | cp=1 | cp=16 (64 KB) | cp=64 (256 KB) | cp=256 (1 MB) |
|---|--:|--:|--:|--:|
| append          | **7.35** | 5.36 | 3.08 | 1.24 |
| random_update   | **1.82** | 1.00 | 1.00 | 1.00 |
| indexed_update  | **1.83** | 1.00 | 1.00 | 1.00 |
| blob            | **5.77** | 2.36 | 1.22 | 1.00 |
| vacuum          | 1.03     | 1.00 | 1.00 | 1.00 |

**Why coarse chunks lose:** the value of page alignment is that an *untouched*
chunk hashes identically across versions. A 256 KB chunk = 64 pages; if *any*
of those 64 pages changed, the whole chunk is new. Per-version new-byte
fractions make this concrete:

- **append**, cp=1: each incremental version rewrites only **6–10%** of the file
  (new pages at the tail + a few b-tree interior pages) → ~7× dedupe.
- **append**, cp=64: the same change dirties **22–35%** of the file, because each
  new tail page drags its whole 256 KB chunk along → only ~3× dedupe.
- **random_update**, cp=1: 500 random row updates touch **~50%** of pages → ~1.8×.
- **random_update**, cp=64: that scatter dirties **100%** of every 256 KB chunk
  → **zero** dedupe.

So page-aware chunking *does* beat naive coarse fixed-size chunking (open
question 2: yes, materially — but only at fine granularity, and only when the
workload is spatially localized).

## Object count and manifest size (the cost of going fine-grained)

| chunk size | append objects | random_update objects | indexed objects |
|---|--:|--:|--:|
| 1 page (4 KB)   | 709  | 3957 | 8897 |
| 16 pages (64 KB)| 65   | 450  | 1025 |
| 64 pages (256 KB)| 31  | 120  | 260  |
| 256 pages (1 MB)| 21   | 30   | 70   |

1-page chunks explode object count (thousands of objects for a few MB) — this
would be operationally painful in a real object store (per-object request
overhead, listing cost, metadata). The JSON manifest also balloons:

| chunk size | manifest as % of file |
|---|--:|
| 1 page   | **3.97%** |
| 16 pages | 0.26% |
| 64 pages | 0.073% |
| 256 pages| 0.026% |

At 1 page the (JSON) manifest alone is ~4% of the file — non-trivial, and an
argument for a compact binary manifest if fine chunking is ever used (open
question 6).

## VACUUM / REINDEX — worst case, correctly visible

The vacuum workload (populate → delete half → `VACUUM; REINDEX`) lands at
**~1.0× dedupe at every chunk size**, including 1-page. VACUUM rebuilds the
database into a fresh file, relocating essentially every page, so almost no
chunk survives. This is the expected failure mode, and crucially it shows up as
**low dedupe, not a hidden corruption** — integrity_check still passes and bytes
still match. ✅ (viability criterion 6). Answer to open question 4: any operation
that rewrites/relocates pages — VACUUM, `REINDEX`, changing `page_size` or
`auto_vacuum`, some `ALTER TABLE` — behaves this way; back-up/restore cycles too.

## WAL mode — you must pack a stable snapshot

With `journal_mode=WAL`, we wrote 5000 rows, checkpointed, then wrote 3000 more
**without** checkpointing (442.6 KB sitting in the `-wal` sidecar), and packed
two snapshots:

- **dirty** (copy of the main `.db` file only): **5000 rows visible** — the
  uncheckpointed 3000 rows are missing, though integrity_check still passes
  (the file is internally consistent, just stale).
- **clean** (after `PRAGMA wal_checkpoint(TRUNCATE)`): **8000 rows visible**.

Conclusion: never pack a live WAL database's main file in isolation. The viable
path is to pack a stable snapshot (checkpoint, `VACUUM INTO`, the backup API, or
a filesystem/storage snapshot of a quiesced file).

## Performance

Pack and unpack are I/O-bound and fast: across all 172 packs, average pack
**55 ms**, unpack **39 ms**, integrity_check **10 ms** (max pack 237 ms on the
largest blob version). Hashing every byte with SHA-256 dominates; for these
sizes it is negligible.

## Answers to the brief's open questions

1. **256 KB vs 1 MB chunk size?** Neither is good for dedupe on update-heavy
   workloads (both ~1×). 256 KB keeps object counts ~4× lower-impact than 1 MB
   is at preserving any locality. For a real system the chunk size is really a
   *range-read granularity* knob (below), not a dedupe knob.
2. **Does page-aware chunking beat normal fixed-size chunking?** Yes, but the win
   is concentrated at fine granularity and localized workloads. At 256 KB+ it is
   barely distinguishable from byte-offset chunking.
3. **Does page locality survive real workloads?** Partially. Append and localized
   updates keep locality; random updates and any global rewrite destroy it.
4. **How often do real ops behave like VACUUM?** Whenever the DB is rebuilt:
   VACUUM, auto-vacuum compaction, `REINDEX`, page-size change, restore-from-dump.
   These are occasional but catastrophic for chunk dedupe.
5. **Compression after chunking?** Yes — high value. Per-chunk zlib shrank
   storage **3–6×** beyond raw splay on the text workloads (e.g. random_update
   15.5 MB → 3.2 MB). It is the single biggest lever here.
6. **Manifest format?** JSON is fine except at 1-page chunking, where it reaches
   ~4% of file size; a compact binary (CBOR/protobuf/fixed-width) would matter
   only if fine chunking is adopted.
7. **Exclude small DBs?** Yes. Per the brief's own thresholds, sub-10 MB DBs
   aren't worth special handling; store them as whole blobs.

## Viability verdict

| Criterion | Result |
|---|---|
| 1. Reconstruction always byte-identical | ✅ 172/172 |
| 2. integrity_check always passes | ✅ 172/172 |
| 3. Append/update show substantial new-byte reduction | ⚠️ Append yes (down to ~6%/version); random/indexed updates only at 1-page |
| 4. 64/256-page chunks give acceptable object counts | ✅ object counts fine, ❌ but dedupe ~1× there |
| 5. Manifest small relative to DB | ✅ at ≥16 pages; ⚠️ ~4% at 1 page |
| 6. VACUUM/REINDEX flagged, not hidden failures | ✅ low dedupe, integrity still ok |

**Bottom line.** Page-splay is a *correct and simple* storage codec and a genuine
win for **append-mostly / localized-update** databases at **fine** chunking. But
there is an inherent tension: the chunk size that dedupes well (1 page) produces
too many objects and a fat manifest, while the chunk size that keeps objects
manageable (256 KB–1 MB) gives almost no dedupe on anything but pure append.

The cleaner answer to *"how well can we compress a changing SQLite database"* is
the **git-pack** column: cross-version **delta compression** (delta + zlib, not
tied to page boundaries) beat page-splay by **3–15×** on the realistic
update/indexed/vacuum workloads, and matched or beat per-chunk zlib everywhere.
If the goal is storage efficiency, a content-defined-chunking + delta + compress
pipeline (what git, restic, borg, and SQLite's own `sqldiff`/`.dump` deltas do)
dominates fixed page-aligned splaying.

### Where page-splay still wins

Its real advantage is **not** raw compression but **random-access reads**: with a
manifest you can fetch just the chunks covering a byte range without
materializing the whole file or replaying a delta chain — which a git-style pack
cannot do cheaply. The `ranges` command quantifies the tradeoff: a 4 KB read
against 256 KB chunks overfetches 64× (one whole chunk per page-sized read), so
the chunk size is really a **range-read granularity** decision. That makes
page-splay most interesting as the substrate for an object-store-backed,
range-readable file abstraction (the eventual FUSE/codec goal) — ideally
combined with per-chunk compression, and with small DBs stored whole.
