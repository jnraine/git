# docx-delta-splay — Benchmark Report

12 versions of an edited document.

## Correctness

Byte-identical reconstruction (cold store): **PASS** for all versions, both modes.
Deflate handling across all entries: {'deflate': 84, 'stored': 12} (`deflate` = reproduced & decomposed; `rawblob` = kept verbatim).

## Storage after all versions

| model | total | vs whole-file |
|---|--:|--:|
| whole-file (verbatim) | 139.8KB | 1.0x |
| git on binary .docx | 127.2KB | 1.1x |
| parts-dedup + lzma (no delta) | 96.8KB | 1.4x |
| **parts-delta + lzma (this scheme)** | **24.6KB** | **5.7x** |
| git on unzipped tree | 20.4KB | 6.8x |

Manifest overhead (parts-delta): 4.7KB. Pack time: 3712.6 ms.

New stored bytes per version (parts-delta), v1..vN:

`10.1KB, 862.0B, 969.0B, 980.0B, 818.0B, 942.0B, 919.0B, 897.0B, 919.0B, 1005.0B, 810.0B, 951.0B`
