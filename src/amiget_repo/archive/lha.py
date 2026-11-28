# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure-Python LHA archive reader and writer.

Reader: header levels 0, 1 and 2 (with extended headers), methods -lh0-, -lh5-,
-lh6-, -lh7- and -lhd-; CRC-16 verification; Amiga-style paths, protection bits
and file comments.  All content is treated as untrusted: sizes are bounded and
paths are classified, never used to write outside a caller-chosen directory.

Writer: header levels 0, 1 and 2, methods -lh0-, -lh5- (own encoder) and -lhd-.
It exists to produce deterministic test fixtures.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .crc16 import crc16
from .lzh import LzhError, decode, encode_lh5

__all__ = [
    "LhaEntry",
    "LhaError",
    "LhaMember",
    "UnsupportedMethod",
    "amiga_protection_string",
    "read_lha",
    "write_lha",
]

SUPPORTED_METHODS = ("-lh0-", "-lh5-", "-lh6-", "-lh7-", "-lhd-")
DEFAULT_MAX_ENTRY = 64 * 1024 * 1024
DEFAULT_MAX_TOTAL = 512 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 65536


class LhaError(ValueError):
    pass


class UnsupportedMethod(LhaError):
    pass


def amiga_protection_string(bits: int) -> str:
    """Render Amiga protection bits as ``hsparwed`` (``-`` for unset).

    In AmigaDOS the RWED bits are *inverted* (set = forbidden); HSPA are normal.
    """
    out = []
    for i, ch in zip(range(7, 3, -1), "hspa", strict=True):
        out.append(ch if bits & (1 << i) else "-")
    for i, ch in zip(range(3, -1, -1), "rwed", strict=True):
        out.append(ch if not bits & (1 << i) else "-")
    return "".join(out)


@dataclass
class LhaMember:
    """One archive member as read from an archive (untrusted)."""

    path: str  # '/'-separated, Latin-1 decoded
    raw_path: bytes
    method: str
    packed_size: int
    size: int
    crc: int
    level: int
    os_id: str
    mtime: int | None  # Unix time (level 2) or naive DOS time converted as UTC
    attributes: int
    comment: str | None
    header_offset: int
    data_offset: int
    is_dir: bool
    ext_types: list[int] = field(default_factory=list)
    unix_mode: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def amiga_protection(self) -> str | None:
        if self.os_id == "A" and self.level < 2:
            return amiga_protection_string(self.attributes & 0xFF)
        return None


def _dos_time(v: int) -> int | None:
    t, d = v & 0xFFFF, v >> 16
    try:
        dt = datetime(
            1980 + (d >> 9), (d >> 5) & 15, d & 31, t >> 11, (t >> 5) & 63, (t & 31) * 2, tzinfo=UTC
        )
    except ValueError:
        return None
    return int(dt.timestamp())


def _to_dos_time(ts: int) -> int:
    dt = datetime.fromtimestamp(ts, UTC)
    if dt.year < 1980:
        dt = datetime(1980, 1, 1, tzinfo=UTC)
    d = ((dt.year - 1980) << 9) | (dt.month << 5) | dt.day
    t = (dt.hour << 11) | (dt.minute << 5) | (dt.second // 2)
    return (d << 16) | t


def _split_name(raw: bytes) -> tuple[bytes, bytes | None]:
    # Amiga LhA stores "name\0comment" in level 0/1 name fields.
    if b"\x00" in raw:
        name, comment = raw.split(b"\x00", 1)
        return name, comment
    return raw, None


def _norm_path(raw: bytes) -> str:
    b = raw.replace(b"\\", b"/").replace(b"\xff", b"/")
    return b.decode("latin-1")


def _parse_ext(data: bytes, pos: int, first_size: int, end_limit: int, m: dict[str, object]) -> int:
    """Parse an extended-header chain; returns position after the chain."""
    size = first_size
    count = 0
    while size:
        if size < 3:
            raise LhaError(f"extended header size {size} too small")
        if pos + size > end_limit:
            raise LhaError("extended header beyond end of archive/header")
        count += 1
        if count > 1024:
            raise LhaError("too many extended headers")
        etype = data[pos]
        body = data[pos + 1 : pos + size - 2]
        (size_next,) = struct.unpack_from("<H", data, pos + size - 2)
        types = m.setdefault("ext_types", [])
        assert isinstance(types, list)
        types.append(etype)
        if etype == 0x00 and len(body) >= 2:
            m["header_crc"] = struct.unpack_from("<H", body, 0)[0]
            m["header_crc_pos"] = pos + 1
        elif etype == 0x01:
            m["filename"] = body
        elif etype == 0x02:
            m["dirname"] = body
        elif etype == 0x3F:
            m["comment"] = body
        elif etype == 0x40 and len(body) >= 2:
            m["dos_attr"] = struct.unpack_from("<H", body, 0)[0]
        elif etype == 0x50 and len(body) >= 2:
            m["unix_mode"] = struct.unpack_from("<H", body, 0)[0]
        elif etype == 0x54 and len(body) >= 4:
            m["unix_mtime"] = struct.unpack_from("<I", body, 0)[0]
        pos += size
        size = size_next
    return pos


def iter_headers(data: bytes, max_entries: int = DEFAULT_MAX_ENTRIES) -> Iterator[LhaMember]:
    pos = 0
    n = len(data)
    count = 0
    sfx = False
    # Skip a self-extracting stub: find the first plausible header.
    if n >= 7 and data[2:4] != b"-l" and data[2:4] != b"-p":
        start = _find_first_header(data)
        if start < 0:
            raise LhaError("no LHA header found")
        pos = start
        sfx = True
    while pos < n:
        if data[pos] == 0 and not _plausible_level2_at(data, pos):
            # Amiga LhA self-extracting files pad members embedded in the stub's
            # hunk to a long-word boundary; skip up to 3 zero bytes before a header.
            if sfx:
                skip = 1
                while skip < 4 and pos + skip < n and data[pos + skip] == 0:
                    skip += 1
                if pos + skip < n and _plausible_header_at(data, pos + skip):
                    pos += skip
                    continue
            break  # end-of-archive marker
        if pos + 22 > n:
            if pos + 1 == n:
                break
            raise LhaError(f"truncated header at offset {pos}")
        count += 1
        if count > max_entries:
            raise LhaError("too many archive entries")
        level = data[pos + 20]
        method = data[pos + 2 : pos + 7].decode("latin-1")
        if not (method.startswith("-") and method.endswith("-")):
            raise LhaError(f"invalid method field {method!r} at offset {pos}")
        m: dict[str, object] = {}
        warnings: list[str] = []
        if level in (0, 1):
            hsize = data[pos]
            hend = pos + hsize + 2
            if hend > n or hsize < 20:
                raise LhaError(f"truncated level-{level} header at offset {pos}")
            csum = sum(data[pos + 2 : hend]) & 0xFF
            if csum != data[pos + 1]:
                raise LhaError(f"header checksum mismatch at offset {pos}")
            packed, size, dostime, attr, _lvl, namelen = struct.unpack_from(
                "<IIIBBB", data, pos + 7
            )
            npos = pos + 22
            if npos + namelen + 2 > hend:
                raise LhaError(f"name overruns header at offset {pos}")
            raw_name = data[npos : npos + namelen]
            (crc,) = struct.unpack_from("<H", data, npos + namelen)
            mtime = _dos_time(dostime)
            os_id = "M"
            data_start = hend
            if level == 0:
                # Optional extension area (OS id + data) may follow the CRC.
                ext_pos = npos + namelen + 2
                if ext_pos < hend:
                    os_id = chr(data[ext_pos])
            else:
                os_pos = npos + namelen + 2
                if os_pos + 3 > hend:
                    raise LhaError(f"level-1 header too short at offset {pos}")
                os_id = chr(data[os_pos])
                (first_ext,) = struct.unpack_from("<H", data, hend - 2)
                ext_end = _parse_ext(data, hend, first_ext, n, m)
                ext_len = ext_end - hend
                if packed < ext_len:
                    raise LhaError(f"level-1 skip size smaller than extended headers at {pos}")
                packed -= ext_len
                data_start = ext_end
            name_part, comment_b = _split_name(raw_name)
            fname = m.get("filename")
            dname = m.get("dirname")
            if isinstance(fname, bytes):
                name_part = fname
            if isinstance(dname, bytes):
                raw_path = dname.rstrip(b"\xff") + (b"\xff" + name_part if name_part else b"")
            else:
                raw_path = name_part
            cmt = m.get("comment")
            if comment_b is None and isinstance(cmt, bytes):
                comment_b = cmt
        elif level == 2:
            if pos + 26 > n:
                raise LhaError(f"truncated level-2 header at offset {pos}")
            (hsize,) = struct.unpack_from("<H", data, pos)
            hend = pos + hsize
            if hend > n or hsize < 26:
                raise LhaError(f"truncated level-2 header at offset {pos}")
            packed, size, mtime_u, attr, _lvl, crc = struct.unpack_from("<IIIBBH", data, pos + 7)
            os_id = chr(data[pos + 23])
            (first_ext,) = struct.unpack_from("<H", data, pos + 24)
            _parse_ext(data, pos + 26, first_ext, hend, m)
            hc = m.get("header_crc")
            if isinstance(hc, int):
                hdr = bytearray(data[pos:hend])
                cpos = m["header_crc_pos"]
                assert isinstance(cpos, int)
                rel = cpos - pos
                hdr[rel : rel + 2] = b"\x00\x00"
                if crc16(bytes(hdr)) != hc:
                    raise LhaError(f"level-2 header CRC mismatch at offset {pos}")
            fname_b = m.get("filename", b"")
            dname_b = m.get("dirname")
            assert isinstance(fname_b, bytes)
            if isinstance(dname_b, bytes):
                raw_path = dname_b.rstrip(b"\xff") + (b"\xff" + fname_b if fname_b else b"")
            else:
                raw_path = fname_b
            cb = m.get("comment")
            comment_b = cb if isinstance(cb, bytes) else None
            mtime = mtime_u
            data_start = hend
        else:
            raise LhaError(f"unsupported header level {level} at offset {pos}")
        umt = m.get("unix_mtime")
        if isinstance(umt, int) and level < 2:
            mtime = umt
        if data_start + packed > n:
            raise LhaError(f"member data truncated at offset {pos}")
        path = _norm_path(raw_path)
        is_dir = method == "-lhd-"
        if is_dir:
            path = path.rstrip("/")
        ext_types = m.get("ext_types", [])
        assert isinstance(ext_types, list)
        unix_mode = m.get("unix_mode")
        yield LhaMember(
            path=path,
            raw_path=raw_path,
            method=method,
            packed_size=packed,
            size=size,
            crc=crc,
            level=level,
            os_id=os_id,
            mtime=mtime,
            attributes=attr if level < 2 else _int_or(m.get("dos_attr"), attr),
            comment=comment_b.decode("latin-1") if comment_b else None,
            header_offset=pos,
            data_offset=data_start,
            is_dir=is_dir,
            ext_types=ext_types,
            unix_mode=unix_mode if isinstance(unix_mode, int) else None,
            warnings=warnings,
        )
        pos = data_start + packed


def _int_or(v: object, default: int) -> int:
    return v if isinstance(v, int) else default


def _plausible_level2_at(data: bytes, pos: int) -> bool:
    return (
        pos + 26 <= len(data)
        and data[pos + 2 : pos + 4] == b"-l"
        and data[pos + 6 : pos + 7] == b"-"
        and data[pos + 20] == 2
    )


def _plausible_header_at(data: bytes, pos: int) -> bool:
    return (
        pos + 22 <= len(data)
        and data[pos + 2 : pos + 4] == b"-l"
        and data[pos + 6 : pos + 7] == b"-"
        and data[pos + 20] in (0, 1, 2)
    )


def _find_first_header(data: bytes) -> int:
    limit = min(len(data), 64 * 1024)
    i = data.find(b"-l", 0, limit)
    while i >= 2:
        if i + 5 <= len(data) and data[i + 4 : i + 5] == b"-" and i - 2 + 21 <= len(data):
            lvl = data[i - 2 + 20]
            if lvl in (0, 1, 2):
                return i - 2
        i = data.find(b"-l", i + 1, limit)
    return -1


def extract_member(data: bytes, m: LhaMember, max_size: int = DEFAULT_MAX_ENTRY) -> bytes:
    """Decompress one member and verify its CRC-16."""
    if m.is_dir:
        return b""
    if m.method not in SUPPORTED_METHODS:
        raise UnsupportedMethod(f"{m.path}: unsupported compression method {m.method}")
    if m.size > max_size:
        raise LhaError(f"{m.path}: uncompressed size {m.size} exceeds limit {max_size}")
    packed = data[m.data_offset : m.data_offset + m.packed_size]
    if m.method == "-lh0-":
        if m.packed_size != m.size:
            raise LhaError(f"{m.path}: stored member with packed size != size")
        out = packed
    else:
        try:
            out = decode(packed, m.size, m.method)
        except LzhError as e:
            raise LhaError(f"{m.path}: {e}") from None
    if crc16(out) != m.crc:
        raise LhaError(f"{m.path}: CRC-16 mismatch")
    return out


def read_lha(
    data: bytes,
    max_entry: int = DEFAULT_MAX_ENTRY,
    max_total: int = DEFAULT_MAX_TOTAL,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> list[tuple[LhaMember, bytes | None, str | None]]:
    """Read every member. Returns (member, content or None, error or None)."""
    out: list[tuple[LhaMember, bytes | None, str | None]] = []
    total = 0
    for m in iter_headers(data, max_entries=max_entries):
        if m.is_dir:
            out.append((m, b"", None))
            continue
        total += m.size
        if total > max_total:
            raise LhaError(f"archive expands beyond {max_total} bytes")
        try:
            content = extract_member(data, m, max_entry)
            out.append((m, content, None))
        except LhaError as e:
            out.append((m, None, str(e)))
    return out


# ------------------------------------------------------------------------------------------
# Writer
# ------------------------------------------------------------------------------------------


@dataclass
class LhaEntry:
    path: str  # '/'-separated
    data: bytes | None = None  # None for a directory
    method: str = "-lh5-"
    level: int = 1
    mtime: int = 1795867200  # 2026-11-28T12:00:00Z
    attributes: int = 0  # Amiga protection byte (0 = ----rwed)
    os_id: str = "A"
    comment: str | None = None


def _ext(etype: int, body: bytes) -> bytes:
    # extended header without its trailing next-size field (added by the chain writer)
    return bytes([etype]) + body


def _chain(exts: list[bytes]) -> tuple[int, bytes]:
    """Returns (first_size, bytes) for an extended header chain."""
    if not exts:
        return 0, b""
    out = bytearray()
    sizes = [len(e) + 2 for e in exts]
    for i, e in enumerate(exts):
        nxt = sizes[i + 1] if i + 1 < len(exts) else 0
        out += e + struct.pack("<H", nxt)
    return sizes[0], bytes(out)


def _compress(e: LhaEntry) -> tuple[str, bytes, int, int]:
    if e.data is None or e.method == "-lhd-":
        return "-lhd-", b"", 0, 0
    data = e.data
    method = e.method
    if not data:
        method = "-lh0-"
    if method == "-lh0-":
        packed = data
    elif method == "-lh5-":
        packed = encode_lh5(data)
    else:
        raise UnsupportedMethod(f"writer does not support {method}")
    return method, packed, len(data), crc16(data)


def _encode_name(path: str) -> bytes:
    b = path.encode("latin-1")
    if b"\x00" in b or b"\xff" in b:
        raise LhaError("invalid character in path")
    return b


def _header(e: LhaEntry) -> tuple[bytes, bytes]:
    method, packed, size, crc = _compress(e)
    path = e.path.strip("/")
    name = _encode_name(path)
    comment = e.comment.encode("latin-1") if e.comment else None
    os_byte = e.os_id.encode("latin-1")
    if e.level == 0:
        if method == "-lhd-":
            raise LhaError("the writer does not emit directory entries in level-0 headers")
        field_name = name + (b"\x00" + comment if comment else b"")
        if len(field_name) > 255 - 24:
            raise LhaError("name too long for a level-0 header")
        body = (
            method.encode("ascii")
            + struct.pack(
                "<IIIBBB",
                len(packed),
                size,
                _to_dos_time(e.mtime),
                e.attributes & 0xFF,
                0,
                len(field_name),
            )
            + field_name
            + struct.pack("<H", crc)
        )
        hdr = bytes([len(body), sum(body) & 0xFF]) + body
        return hdr, packed
    if e.level == 1:
        if "/" in path and method != "-lhd-":
            dname, base = path.rsplit("/", 1)
        elif method == "-lhd-":
            dname, base = path, ""
        else:
            dname, base = "", path
        field_name = _encode_name(base) + (b"\x00" + comment if comment else b"")
        exts = []
        if dname:
            exts.append(_ext(0x02, _encode_name(dname).replace(b"/", b"\xff") + b"\xff"))
        first, chain = _chain(exts)
        body = (
            method.encode("ascii")
            + struct.pack(
                "<IIIBBB",
                len(packed) + len(chain),
                size,
                _to_dos_time(e.mtime),
                e.attributes & 0xFF,
                1,
                len(field_name),
            )
            + field_name
            + struct.pack("<H", crc)
            + os_byte
            + struct.pack("<H", first)
        )
        if len(body) > 255:
            raise LhaError("level-1 base header too long")
        hdr = bytes([len(body), sum(body) & 0xFF]) + body + chain
        return hdr, packed
    if e.level == 2:
        if method == "-lhd-":
            dname, base = path, ""
        elif "/" in path:
            dname, base = path.rsplit("/", 1)
        else:
            dname, base = "", path
        exts = [_ext(0x00, b"\x00\x00"), _ext(0x01, _encode_name(base))]
        if dname:
            exts.append(_ext(0x02, _encode_name(dname).replace(b"/", b"\xff") + b"\xff"))
        if comment:
            exts.append(_ext(0x3F, comment))
        exts.append(_ext(0x40, struct.pack("<H", e.attributes & 0xFFFF)))
        first, chain = _chain(exts)
        total = 26 + len(chain)
        pad = b""
        if total % 256 == 0:
            pad = b"\x00"  # avoid a header whose first byte would read as end-of-archive
            total += 1
        hdr = bytearray(
            struct.pack("<H", total)
            + method.encode("ascii")
            + struct.pack("<IIIBBH", len(packed), size, e.mtime & 0xFFFFFFFF, 0x20, 2, crc)
            + os_byte
            + struct.pack("<H", first)
            + chain
            + pad
        )
        # header CRC: the first extended header (0x00) body starts at offset 27
        hcrc = crc16(bytes(hdr))
        struct.pack_into("<H", hdr, 27, hcrc)
        return bytes(hdr), packed
    raise LhaError(f"unsupported header level {e.level}")


def write_lha(entries: list[LhaEntry]) -> bytes:
    out = bytearray()
    for e in entries:
        hdr, packed = _header(e)
        out += hdr + packed
    out += b"\x00"
    return bytes(out)
