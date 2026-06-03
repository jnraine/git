# SQLite Page-Splay Codec — Benchmark Report

Generated with 10 versions per standard workload, page size 4096.

## Correctness

All **172** (workload × chunk-size × version) packs reconstructed **byte-identically** and passed `PRAGMA integrity_check`.

## Storage cost after all versions

`whole-file` = every version stored verbatim. `splay-raw` = page-splay unique chunks (this prototype). `splay-zlib` = same chunks, zlib'd. `git-pack` = all versions in a repacked git repo (delta+zlib).

| workload | chunk_pages | chunk_size | objects | whole-file | splay-raw | splay-zlib | git-pack | dedupe× |
|---|--:|--:|--:|--:|--:|--:|--:|--:|
| append | 1 | 4.0KB | 709 | 20.4MB | 2.8MB | 589.6KB | 429.8KB | 7.353 |
| append | 16 | 64.0KB | 65 | 20.4MB | 3.8MB | 636.2KB | 429.8KB | 5.358 |
| append | 64 | 256.0KB | 31 | 20.4MB | 6.6MB | 1.0MB | 429.8KB | 3.079 |
| append | 256 | 1.0MB | 21 | 20.4MB | 16.4MB | 2.6MB | 429.8KB | 1.244 |
| random_update | 1 | 4.0KB | 3957 | 28.1MB | 15.5MB | 3.2MB | 1.0MB | 1.819 |
| random_update | 16 | 64.0KB | 450 | 28.1MB | 28.1MB | 4.5MB | 1.0MB | 1.0 |
| random_update | 64 | 256.0KB | 120 | 28.1MB | 28.1MB | 4.4MB | 1.0MB | 1.0 |
| random_update | 256 | 1.0MB | 30 | 28.1MB | 28.1MB | 4.4MB | 1.0MB | 1.0 |
| indexed_update | 1 | 4.0KB | 8897 | 63.8MB | 34.8MB | 6.6MB | 2.0MB | 1.834 |
| indexed_update | 16 | 64.0KB | 1025 | 63.8MB | 63.8MB | 10.1MB | 2.0MB | 1.0 |
| indexed_update | 64 | 256.0KB | 260 | 63.8MB | 63.8MB | 9.9MB | 2.0MB | 1.0 |
| indexed_update | 256 | 1.0MB | 70 | 63.8MB | 63.8MB | 9.9MB | 2.0MB | 1.0 |
| blob | 1 | 4.0KB | 1656 | 37.3MB | 6.5MB | 5.4MB | 5.2MB | 5.765 |
| blob | 16 | 64.0KB | 257 | 37.3MB | 15.8MB | 13.3MB | 5.2MB | 2.361 |
| blob | 64 | 256.0KB | 127 | 37.3MB | 30.5MB | 25.8MB | 5.2MB | 1.221 |
| blob | 256 | 1.0MB | 42 | 37.3MB | 37.3MB | 31.5MB | 5.2MB | 1.0 |
| vacuum | 1 | 4.0KB | 1979 | 8.0MB | 7.7MB | 1.4MB | 1023.9KB | 1.034 |
| vacuum | 16 | 64.0KB | 130 | 8.0MB | 8.0MB | 1.1MB | 1023.9KB | 1.0 |
| vacuum | 64 | 256.0KB | 33 | 8.0MB | 8.0MB | 1.1MB | 1023.9KB | 1.0 |
| vacuum | 256 | 1.0MB | 10 | 8.0MB | 8.0MB | 1.1MB | 1023.9KB | 1.0 |

## WAL-mode finding

At the moment of the 'dirty' copy the -wal sidecar held **442.6KB** of uncheckpointed data.

- **dirty** snapshot: 5000 rows visible, integrity_ok=True, size=724.0KB
- **clean** snapshot: 8000 rows visible, integrity_ok=True, size=1.1MB

The `clean` (checkpointed) snapshot sees all rows; the `dirty` copy of the main file alone is missing the uncheckpointed rows. **A stable snapshot is required** — never pack a live WAL database's main file in isolation.

## Reading the results

- **Append / localized updates**: new bytes per version should be a small fraction of the file → high dedupe, especially at small chunk sizes.
- **VACUUM/REINDEX**: relocates most pages → dedupe collapses (this is the intended worst case, and it shows up as low dedupe rather than a hidden failure).
- **1-page chunks** maximise dedupe but explode object count; **64–256 pages** trade a little dedupe for far fewer objects.

See `results.csv` for the full per-version table.
