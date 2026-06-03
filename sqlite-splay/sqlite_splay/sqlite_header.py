"""SQLite file header detection and page-size extraction.

The only SQLite knowledge this prototype needs lives here. We deliberately do
NOT understand tables, b-trees, rowids or indexes (see Non-Goals); we just read
the fixed 100-byte database header to learn the page size.

Reference: https://www.sqlite.org/fileformat2.html (section 1.3, header).
"""

from __future__ import annotations

from dataclasses import dataclass

SQLITE_MAGIC = b"SQLite format 3\x00"  # 16 bytes at offset 0
PAGE_SIZE_OFFSET = 16  # 2-byte big-endian page size lives at bytes 16..17


class HeaderError(ValueError):
    """Raised when a file does not look like a valid SQLite database."""


@dataclass(frozen=True)
class SqliteInfo:
    page_size: int
    has_magic: bool


def _is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def read_page_size(data: bytes) -> int:
    """Return the page size encoded in a SQLite header.

    Rules (from the design doc / SQLite spec):
      * value 1 means 65536 bytes
      * otherwise a big-endian 16-bit integer
      * must be a power of two between 512 and 65536
    """
    if len(data) < PAGE_SIZE_OFFSET + 2:
        raise HeaderError("file too short to contain a SQLite header")
    raw = int.from_bytes(data[PAGE_SIZE_OFFSET : PAGE_SIZE_OFFSET + 2], "big")
    page_size = 65536 if raw == 1 else raw
    if not _is_power_of_two(page_size) or not (512 <= page_size <= 65536):
        raise HeaderError(f"invalid page size {page_size} (raw field {raw})")
    return page_size


def inspect(data: bytes, force: bool = False) -> SqliteInfo:
    """Inspect a database file's leading bytes.

    If the magic header is missing this raises unless ``force`` is set, in which
    case we fall back to a 4096-byte page size so malformed files can still be
    round-tripped for testing.
    """
    has_magic = data[: len(SQLITE_MAGIC)] == SQLITE_MAGIC
    if not has_magic:
        if not force:
            raise HeaderError(
                "missing 'SQLite format 3\\0' header; pass force=True to override"
            )
        return SqliteInfo(page_size=4096, has_magic=False)
    return SqliteInfo(page_size=read_page_size(data), has_magic=True)
