# SPDX-License-Identifier: GPL-3.0-or-later
"""AmigaDOS hunk files, WHDLoad slaves (SPEC-006 §8) and ``$VER:`` strings."""

from __future__ import annotations

import re
import struct
from dataclasses import asdict, dataclass, field
from typing import Any

__all__ = [
    "HUNK_MAGIC",
    "HunkError",
    "Slave",
    "find_ver_strings",
    "first_code_hunk",
    "is_hunk_file",
    "parse_slave",
    "build_hunk_file",
    "build_slave",
]

HUNK_MAGIC = 0x000003F3
HUNK_UNIT, HUNK_NAME, HUNK_CODE, HUNK_DATA, HUNK_BSS = 0x3E7, 0x3E8, 0x3E9, 0x3EA, 0x3EB
HUNK_RELOC32, HUNK_RELOC16, HUNK_RELOC8, HUNK_EXT, HUNK_SYMBOL = 0x3EC, 0x3ED, 0x3EE, 0x3EF, 0x3F0
HUNK_DEBUG, HUNK_END, HUNK_HEADER, HUNK_OVERLAY, HUNK_BREAK = 0x3F1, 0x3F2, 0x3F3, 0x3F5, 0x3F6
HUNK_DREL32, HUNK_DREL16, HUNK_DREL8, HUNK_LIB, HUNK_INDEX = 0x3F7, 0x3F8, 0x3F9, 0x3FA, 0x3FB
HUNK_RELOC32SHORT, HUNK_RELRELOC32 = 0x3FC, 0x3FD
MAX_HUNKS = 65536
SLAVE_SECURITY = bytes.fromhex("70FF4E75")
WHDLB_REQ68020 = 1 << 4  # advisory, see DECISIONS D-016
WHDLB_REQAGA = 1 << 5  # advisory, see DECISIONS D-016


class HunkError(ValueError):
    pass


def is_hunk_file(data: bytes) -> bool:
    return len(data) >= 4 and struct.unpack_from(">I", data, 0)[0] == HUNK_MAGIC


class _R:
    def __init__(self, data: bytes) -> None:
        self.d = data
        self.p = 0

    def u32(self) -> int:
        if self.p + 4 > len(self.d):
            raise HunkError("unexpected end of hunk file")
        v: int = struct.unpack_from(">I", self.d, self.p)[0]
        self.p += 4
        return v

    def u16(self) -> int:
        if self.p + 2 > len(self.d):
            raise HunkError("unexpected end of hunk file")
        v: int = struct.unpack_from(">H", self.d, self.p)[0]
        self.p += 2
        return v

    def skip_longs(self, n: int) -> None:
        if n > (len(self.d) - self.p) // 4:
            raise HunkError("hunk data overruns the file")
        self.p += 4 * n

    def bytes(self, n: int) -> bytes:
        if self.p + n > len(self.d):
            raise HunkError("hunk data overruns the file")
        b = self.d[self.p : self.p + n]
        self.p += n
        return b


def first_code_hunk(data: bytes) -> bytes:
    """Return the data of the first HUNK_CODE of an executable hunk file."""
    r = _R(data)
    if r.u32() != HUNK_HEADER:
        raise HunkError("not an AmigaDOS executable (no HUNK_HEADER)")
    # resident library names (obsolete): list of (longs, name) terminated by 0
    while True:
        n = r.u32()
        if n == 0:
            break
        r.skip_longs(n)
    table_size = r.u32()
    first = r.u32()
    last = r.u32()
    if last < first or last - first + 1 > MAX_HUNKS or table_size > MAX_HUNKS:
        raise HunkError("implausible hunk table")
    for _ in range(last - first + 1):
        size = r.u32()
        if (size >> 30) == 3:
            r.u32()  # extended memory attributes
    while r.p < len(data):
        word = r.u32()
        htype = word & 0x3FFFFFFF
        if htype == HUNK_CODE:
            n = r.u32() & 0x3FFFFFFF
            return r.bytes(4 * n)
        if htype in (HUNK_DATA,):
            r.skip_longs(r.u32() & 0x3FFFFFFF)
        elif htype == HUNK_BSS:
            r.u32()
        elif htype in (
            HUNK_RELOC32,
            HUNK_RELOC16,
            HUNK_RELOC8,
            HUNK_DREL32,
            HUNK_DREL16,
            HUNK_DREL8,
        ):
            while True:
                n = r.u32()
                if n == 0:
                    break
                r.u32()
                r.skip_longs(n)
        elif htype in (HUNK_RELOC32SHORT, HUNK_RELRELOC32):
            words = 0
            while True:
                n = r.u16()
                words += 1
                if n == 0:
                    break
                r.u16()
                r.bytes(2 * n)
                words += 1 + n
            if words % 2:
                r.u16()  # long-word alignment
        elif htype in (HUNK_SYMBOL,):
            while True:
                n = r.u32()
                if n == 0:
                    break
                r.skip_longs(n & 0xFFFFFF)
                r.u32()
        elif htype in (HUNK_DEBUG, HUNK_NAME):
            r.skip_longs(r.u32())
        elif htype in (HUNK_END, HUNK_BREAK):
            continue
        else:
            raise HunkError(f"unsupported hunk type 0x{htype:x} before the first code hunk")
    raise HunkError("no HUNK_CODE found")


@dataclass
class Slave:
    version: int
    flags: int
    base_mem_size: int
    exec_install: int
    game_loader: int
    current_dir: str | None
    dont_cache: int
    key_debug: int | None
    key_exit: int | None
    exp_mem: int | None
    name: str | None
    copy: str | None
    info: str | None
    kick_name: str | None
    kick_size: int | None
    kick_crc: int | None
    config: str | None
    advisory: dict[str, bool] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _cstr(code: bytes, base: int, rel: int) -> str | None:
    if rel == 0:
        return None
    off = base + rel
    if not 0 <= off < len(code):
        return None
    end = code.find(b"\x00", off)
    if end < 0:
        return None  # unterminated within the hunk → unknown
    return code[off:end].decode("latin-1")


def parse_slave(data: bytes) -> Slave:
    """Parse the WHDLoadSlave structure at the start of the first code hunk."""
    code = first_code_hunk(data)
    if len(code) < 32 or code[4:12] != b"WHDLOADS":
        raise HunkError("first code hunk does not start with a WHDLoadSlave structure")
    if code[0:4] != SLAVE_SECURITY:
        # Recorded but not fatal: some very old slaves use different first instructions.
        pass
    (ver, flags, basemem, execinst, loader, curdir, dontcache) = struct.unpack_from(
        ">HHIIHHH", code, 12
    )

    def u8(off: int) -> int | None:
        return code[off] if off < len(code) else None

    def u16(off: int) -> int | None:
        return struct.unpack_from(">H", code, off)[0] if off + 2 <= len(code) else None

    def u32(off: int) -> int | None:
        return struct.unpack_from(">I", code, off)[0] if off + 4 <= len(code) else None

    def s(off: int) -> str | None:
        rel = u16(off)
        return _cstr(code, 0, rel) if rel is not None else None

    expmem = u32(32) if ver >= 8 else None
    if expmem is not None and expmem >= 0x80000000:
        expmem -= 1 << 32
    return Slave(
        version=ver,
        flags=flags,
        base_mem_size=basemem,
        exec_install=execinst,
        game_loader=loader,
        current_dir=_cstr(code, 0, curdir),
        dont_cache=dontcache,
        key_debug=u8(30) if ver >= 4 else None,
        key_exit=u8(31) if ver >= 4 else None,
        exp_mem=expmem,
        name=s(36) if ver >= 10 else None,
        copy=s(38) if ver >= 10 else None,
        info=s(40) if ver >= 10 else None,
        kick_name=s(42) if ver >= 16 else None,
        kick_size=u32(44) if ver >= 16 else None,
        kick_crc=u16(48) if ver >= 16 else None,
        config=s(50) if ver >= 17 else None,
        advisory={
            "requires_68020": bool(flags & WHDLB_REQ68020),
            "requires_aga": bool(flags & WHDLB_REQAGA),
        },
    )


_VER_RE = re.compile(rb"\$VER:[ \t]*([^\x00\n\r]{0,200})")


def find_ver_strings(data: bytes, limit: int = 8) -> list[str]:
    out = []
    for m in _VER_RE.finditer(data):
        out.append(("$VER: " + m.group(1).decode("latin-1")).strip())
        if len(out) >= limit:
            break
    return out


def build_hunk_file(code: bytes, data_hunk: bytes | None = None) -> bytes:
    """Build a minimal valid executable: HUNK_HEADER, HUNK_CODE[, HUNK_DATA], HUNK_END."""

    def pad(b: bytes) -> bytes:
        return b + b"\x00" * (-len(b) % 4)

    hunks = [pad(code)] + ([pad(data_hunk)] if data_hunk is not None else [])
    out = struct.pack(">IIIII", HUNK_HEADER, 0, len(hunks), 0, len(hunks) - 1)
    for h in hunks:
        out += struct.pack(">I", len(h) // 4)
    out += (
        struct.pack(">II", HUNK_CODE, len(hunks[0]) // 4) + hunks[0] + struct.pack(">I", HUNK_END)
    )
    if data_hunk is not None:
        out += (
            struct.pack(">II", HUNK_DATA, len(hunks[1]) // 4)
            + hunks[1]
            + struct.pack(">I", HUNK_END)
        )
    return out


def build_slave(
    ws_version: int,
    name: str,
    copy: str,
    info: str,
    current_dir: str = "data",
    flags: int = 0,
    base_mem: int = 0x80000,
) -> bytes:
    """Build a synthetic slave (hunk file) with a valid WHDLoadSlave header."""
    header_len = 52
    strings = bytearray()
    offsets: dict[str, int] = {}
    for key, val in (("dir", current_dir), ("name", name), ("copy", copy), ("info", info)):
        offsets[key] = header_len + len(strings)
        strings += val.encode("latin-1") + b"\x00"
    loader_off = header_len + len(strings)
    loader_off += loader_off % 2
    body = bytearray(SLAVE_SECURITY + b"WHDLOADS")
    body += struct.pack(
        ">HHIIHHHBBi",
        ws_version,
        flags,
        base_mem,
        0,
        loader_off,
        offsets["dir"],
        0,
        0x58,  # keydebug F9 (raw key code, synthetic)
        0x59,  # keyexit F10
        0,
    )
    body += struct.pack(">HHHHIHH", offsets["name"], offsets["copy"], offsets["info"], 0, 0, 0, 0)
    assert len(body) == header_len
    body += strings
    body += b"\x00" * (loader_off - len(body))
    body += bytes.fromhex("4E75")  # rts: synthetic game loader stub
    return build_hunk_file(bytes(body))
