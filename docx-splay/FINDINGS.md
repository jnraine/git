# Findings: byte-identical delta storage for `.docx`

Results from `./docx-splay bench --workdir tmp/ --versions 12` (12 versions of an
edited document: each version appends ~5 paragraphs and edits ~3, bumps the
`docProps/core.xml` timestamp; styles/theme/rels/media stay constant). Full
auto-generated report in `sample-results/REPORT.md`.

## TL;DR

1. **Byte-identical reconstruction works**, from a cold store, for every version
   in both modes — including a deliberately unreproducible DEFLATE stream that
   correctly falls back to verbatim storage. ✅
2. **You must decompose the ZIP first.** Committing the binary `.docx` to git
   barely helps (1.1× vs whole-file) — small edits avalanche through the DEFLATE
   stream. Cracking the ZIP open changes everything.
3. **Decompose → delta → compress gives ~5.7×** here, with each new version
   adding **< 1 KB** of storage versus ~11.6 KB for the whole file.

## Storage after 12 versions

| model | total | vs whole-file |
|---|--:|--:|
| whole-file (verbatim) | 139.8 KB | 1.0× |
| git on the binary `.docx` | 127.2 KB | 1.1× |
| parts-dedup + lzma (no delta) | 96.8 KB | 1.4× |
| **parts-delta + lzma (this scheme)** | **24.6 KB** | **5.7×** |
| git on the *unzipped* tree | 20.4 KB | 6.8× |

New stored bytes per version (parts-delta): `10.1 KB` for the v1 base, then
**~0.8–1.0 KB per subsequent version**. The base plus the manifest dominate the
total; incremental deltas are tiny — exactly the goal.

### What each row teaches

- **git on binary `.docx` (1.1×)** — the baseline failure. DEFLATE is
  high-entropy, so a localized text edit produces a globally different
  compressed stream; git's delta finds almost nothing to share. This is *why*
  the naive "just commit it" approach disappoints.
- **parts-dedup (1.4×)** — merely unzipping and content-addressing the
  uncompressed parts already helps: unchanged parts (styles, theme, rels, the
  media blob) dedupe to one copy. But the part that *does* change
  (`document.xml`) is re-stored whole each version.
- **parts-delta (5.7×)** — adding a cross-version delta on `document.xml` is the
  win: each version stores only the edited region.
- **git on unzipped tree (6.8×)** — the same principle (delta raw XML), and it
  edges out this prototype because git packs *all* objects into one shared
  compression context with cross-object deltas, whereas we compress each
  per-version delta independently. The gap is framing overhead, not approach.

## Two prototype inefficiencies I measured and fixed

- **Fat manifest.** The first cut used pretty JSON manifests = **25 KB of 48.8 KB
  total (51%!)**. Manifests are near-identical between versions, so storing them
  as a delta+lzma chain dropped that to **4.7 KB** and the overall result from
  2.9× → 5.7×.
- **Per-object compression framing.** Switching object compression to *headerless*
  raw-LZMA2 (`FORMAT_RAW`) removed the ~60-byte `.xz` container per object —
  significant when storing hundreds of ~900-byte deltas.

Remaining gap to git is the lack of a *shared* compression window across
objects/versions; closing it would mean packing objects together (what git's
packfiles do) — out of scope for this prototype.

## The critical caveat: DEFLATE reproducibility

This whole approach needs to **re-create each member's exact original compressed
bytes**. We do that by searching a grid of zlib parameters. Coverage measured
directly:

| writer strategy | reproduced by our grid? |
|---|---|
| DEFAULT (the usual one) | ✅ at any level / memLevel |
| FILTERED | ✅ |
| FIXED | ✅ |
| HUFFMAN_ONLY | ❌ → `rawblob` fallback |
| RLE | ❌ → `rawblob` fallback |

- **zlib-based producers** — python-docx, Apache POI, LibreOffice, anything using
  zlib at default strategy — reproduce at ~**100%**, which is the regime the 5.7×
  result was measured in (and is honestly optimistic because the benchmark files
  are written by Python's `zipfile`).
- **Non-zlib DEFLATE** (some versions of Microsoft Word may use a different
  encoder) might not be reproducible. Such members fall back to `rawblob`: still
  **byte-exact**, but those parts no longer delta. If the *changing* part
  (`document.xml`) is among them, the scheme degrades toward the git-on-binary
  case for that part. **Mitigation:** widen the grid (more memLevels/strategies),
  or detect the producer; a real implementation should report the reproduce rate
  and, when it is low, either fall back to whole-file or to a deflate
  re-implementation that bit-matches the source encoder.

## Answers to the implicit questions

- **Can you store a `.docx` as a series of versions without blowing up?** Yes —
  but only after decomposing the container. ~5.7× here, < 1 KB per incremental
  version, all byte-identical.
- **Is "uncompress → delta → recompress" the right shape?** Yes. The measurable
  ordering is: decompose (necessary), delta (the big lever), compress (with a
  headerless codec and a deltad manifest to avoid overhead).
- **Should you just use git on the unzipped parts instead?** Operationally,
  often yes — it matched/beat this prototype with far less code, *provided* you
  store the **unzipped** tree (committing the binary `.docx` does not work). The
  reasons to build a dedicated codec anyway: (a) git-on-unzipped does not give
  you back the **byte-identical original `.docx`** unless you also capture the
  exact ZIP framing + deflate parameters (which is precisely the hard part this
  prototype solves), and (b) a codec can store directly to an object store
  behind a normal file abstraction.

## Viability verdict

| criterion | result |
|---|--:|
| Byte-identical reconstruction, every version | ✅ |
| Graceful, exact fallback for odd DEFLATE streams | ✅ (`rawblob`) |
| Substantial reduction vs whole-file for edits | ✅ 5.7×, < 1 KB/version |
| Beats naive git-on-binary | ✅ by ~5× |
| Beats git-on-unzipped | ❌ (6.8× vs 5.7×; gap is shared-window framing) |

**Bottom line.** Decompose-then-delta-then-compress is the right idea and works
byte-exactly. The dominant lever is decomposing the ZIP; delta and a headerless
codec do the rest. For pure storage efficiency, git over the *unzipped* parts is
a strong, low-effort baseline — but it does not by itself round-trip to the exact
original `.docx`, which is what makes the dedicated codec (and its
deflate-reproduce-or-fallback core) worthwhile.
