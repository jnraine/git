"""Byte-exact ZIP container model.

A .docx is a ZIP. To rebuild it byte-for-byte we must NOT re-zip (a fresh zip
would differ in compressor output, metadata ordering, extra fields, etc.).
Instead we slice the original into verbatim segments and transform only the
per-entry *file data*:

    [prefix] [entry_0] [entry_1] ... [trailer]
    entry := [local header (verbatim)] [file data] [data descriptor (verbatim?)]
    trailer := central directory + EOCD + comment (verbatim)

For each entry's file data we try, when it is DEFLATE-compressed, to recover the
*uncompressed* bytes AND a set of zlib parameters that reproduce the exact
original compressed stream. If we find them we can store the uncompressed
content (which deltas/compresses well) and re-deflate on demand. If we cannot
reproduce it, we keep the compressed bytes verbatim -- always byte-exact.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

LFH_SIG = b"PK\x03\x04"
CDH_SIG = b"PK\x01\x02"
EOCD_SIG = b"PK\x05\x06"
DD_SIG = b"PK\x07\x08"

METHOD_STORED = 0
METHOD_DEFLATE = 8

# zlib parameter grid we try when reproducing a deflate stream. zipfile/most
# tools use level 6, memLevel 8, default strategy -- listed first for speed.
_LEVELS = [6, 9, 8, 7, 5, 4, 3, 2, 1]
_MEMLEVELS = [8, 9]
_STRATEGIES = [zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED, zlib.Z_FIXED]


@dataclass
class DataPlan:
    """How to rebuild one entry's file data."""
    mode: str            # 'stored' | 'deflate' | 'rawblob'
    content: bytes       # uncompressed bytes (stored/deflate) OR raw compressed (rawblob)
    params: tuple | None # (level, memLevel, strategy) for mode == 'deflate'


@dataclass
class Entry:
    name: str
    local_header: bytes
    descriptor: bytes
    plan: DataPlan


@dataclass
class ZipModel:
    prefix: bytes
    entries: list
    trailer: bytes


def _reproduce_deflate(raw: bytes, original: bytes) -> tuple | None:
    """Find (level, memLevel, strategy) whose raw-deflate output == original."""
    for level in _LEVELS:
        for memlevel in _MEMLEVELS:
            for strategy in _STRATEGIES:
                co = zlib.compressobj(level, zlib.DEFLATED, -15, memlevel, strategy)
                out = co.compress(raw) + co.flush()
                if out == original:
                    return (level, memlevel, strategy)
    return None


def redeflate(plan: DataPlan) -> bytes:
    """Inverse of the data planning: produce the original file-data bytes."""
    if plan.mode == "stored":
        return plan.content
    if plan.mode == "rawblob":
        return plan.content
    if plan.mode == "deflate":
        level, memlevel, strategy = plan.params
        co = zlib.compressobj(level, zlib.DEFLATED, -15, memlevel, strategy)
        return co.compress(plan.content) + co.flush()
    raise ValueError(f"unknown plan mode {plan.mode}")


def _find_eocd(data: bytes) -> int:
    # EOCD is near the end; scan back over the (<=65535-byte) comment field.
    start = max(0, len(data) - (22 + 65535))
    idx = data.rfind(EOCD_SIG, start)
    if idx < 0:
        raise ValueError("not a zip: EOCD signature not found")
    return idx


def parse(data: bytes) -> ZipModel:
    """Parse a ZIP into verbatim segments + per-entry data plans.

    Uses the central directory as the authoritative source of entry offsets and
    compressed sizes, then captures local headers/data/descriptors verbatim.
    """
    eocd = _find_eocd(data)
    total = struct.unpack_from("<H", data, eocd + 10)[0]
    cd_size = struct.unpack_from("<I", data, eocd + 12)[0]
    cd_offset = struct.unpack_from("<I", data, eocd + 16)[0]

    # Walk the central directory to collect entry metadata in offset order.
    records = []
    pos = cd_offset
    for _ in range(total):
        if data[pos : pos + 4] != CDH_SIG:
            raise ValueError("central directory header signature mismatch")
        flag = struct.unpack_from("<H", data, pos + 8)[0]
        method = struct.unpack_from("<H", data, pos + 10)[0]
        comp_size = struct.unpack_from("<I", data, pos + 20)[0]
        name_len = struct.unpack_from("<H", data, pos + 28)[0]
        extra_len = struct.unpack_from("<H", data, pos + 30)[0]
        comment_len = struct.unpack_from("<H", data, pos + 32)[0]
        lho = struct.unpack_from("<I", data, pos + 42)[0]
        name = data[pos + 46 : pos + 46 + name_len].decode("utf-8", "replace")
        records.append((lho, name, method, flag, comp_size))
        pos += 46 + name_len + extra_len + comment_len

    records.sort(key=lambda r: r[0])
    first_off = records[0][0] if records else cd_offset
    prefix = data[:first_off]

    entries = []
    for lho, name, method, flag, comp_size in records:
        if data[lho : lho + 4] != LFH_SIG:
            raise ValueError(f"local header signature mismatch for {name}")
        ln_name = struct.unpack_from("<H", data, lho + 26)[0]
        ln_extra = struct.unpack_from("<H", data, lho + 28)[0]
        lh_len = 30 + ln_name + ln_extra
        local_header = data[lho : lho + lh_len]
        data_start = lho + lh_len
        file_data = data[data_start : data_start + comp_size]
        after = data_start + comp_size

        descriptor = b""
        if flag & 0x08:  # data descriptor follows
            if data[after : after + 4] == DD_SIG:
                descriptor = data[after : after + 16]
            else:
                descriptor = data[after : after + 12]

        plan = _plan_data(method, file_data)
        entries.append(Entry(name, local_header, descriptor, plan))

    # Everything from the central directory to EOF is captured verbatim.
    trailer = data[cd_offset:]
    model = ZipModel(prefix, entries, trailer)

    rebuilt = rebuild(model)
    if rebuilt != data:
        raise ValueError("zip model failed self-check (unsupported layout)")
    return model


def _plan_data(method: int, file_data: bytes) -> DataPlan:
    if method == METHOD_STORED:
        return DataPlan("stored", file_data, None)
    if method == METHOD_DEFLATE:
        try:
            raw = zlib.decompress(file_data, -15)
        except zlib.error:
            return DataPlan("rawblob", file_data, None)
        params = _reproduce_deflate(raw, file_data)
        if params is not None:
            return DataPlan("deflate", raw, params)
        return DataPlan("rawblob", file_data, None)
    # Other methods (bzip2, lzma-in-zip, ...) -> keep verbatim.
    return DataPlan("rawblob", file_data, None)


def rebuild(model: ZipModel) -> bytes:
    out = bytearray(model.prefix)
    for e in model.entries:
        out += e.local_header
        out += redeflate(e.plan)
        out += e.descriptor
    out += model.trailer
    return bytes(out)
