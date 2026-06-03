"""A small, dependency-free copy/insert binary delta (VCDIFF-lite).

Across versions of a *decompressed* docx part (e.g. word/document.xml), most
bytes are unchanged and live at shifted offsets, so a copy/insert delta encodes
the difference compactly. The serialized delta is then handed to a general
compressor (lzma) by the caller -- i.e. "delta, then compress".

Format (all integers are unsigned LEB128 varints):

    stream := op*
    op     := COPY  (tag 0): varint length, varint source_offset
            | INSERT(tag 1): varint length, <length literal bytes>

Reconstruction needs only the base bytes plus this stream.
"""

from __future__ import annotations

MIN_MATCH = 16  # shortest run worth encoding as a COPY


def _write_varint(out: bytearray, n: int) -> None:
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7


def diff(base: bytes, target: bytes) -> bytes:
    """Encode ``target`` as a copy/insert delta against ``base``."""
    # Index every MIN_MATCH-byte window of base by its bytes -> latest position.
    index: dict[bytes, int] = {}
    for i in range(len(base) - MIN_MATCH + 1):
        index[base[i : i + MIN_MATCH]] = i

    out = bytearray()
    pending = bytearray()  # literal bytes not yet flushed
    n = len(target)
    i = 0

    def flush_literals() -> None:
        if pending:
            out.append(1)  # INSERT
            _write_varint(out, len(pending))
            out.extend(pending)
            pending.clear()

    while i < n:
        window = target[i : i + MIN_MATCH]
        pos = index.get(window, -1) if len(window) == MIN_MATCH else -1
        if pos < 0:
            pending.append(target[i])
            i += 1
            continue
        # Extend the match as far as it agrees with base.
        length = MIN_MATCH
        while (
            i + length < n
            and pos + length < len(base)
            and target[i + length] == base[pos + length]
        ):
            length += 1
        flush_literals()
        out.append(0)  # COPY
        _write_varint(out, length)
        _write_varint(out, pos)
        i += length

    flush_literals()
    return bytes(out)


def apply(base: bytes, delta: bytes) -> bytes:
    """Reconstruct the target from ``base`` and a delta produced by :func:`diff`."""
    out = bytearray()
    pos = 0
    end = len(delta)
    while pos < end:
        tag = delta[pos]
        pos += 1
        if tag == 0:  # COPY
            length, pos = _read_varint(delta, pos)
            src, pos = _read_varint(delta, pos)
            out.extend(base[src : src + length])
        elif tag == 1:  # INSERT
            length, pos = _read_varint(delta, pos)
            out.extend(delta[pos : pos + length])
            pos += length
        else:
            raise ValueError(f"bad delta tag {tag} at {pos - 1}")
    return bytes(out)
