# SPDX-License-Identifier: GPL-3.0-or-later
"""CRC-16 as used by LHA (CRC-16/ARC: reflected polynomial 0xA001, init 0)."""

from __future__ import annotations

__all__ = ["crc16"]


def _make_table() -> list[int]:
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
        table.append(c)
    return table


_TABLE = _make_table()


def crc16(data: bytes, crc: int = 0) -> int:
    t = _TABLE
    for b in data:
        crc = (crc >> 8) ^ t[(crc ^ b) & 0xFF]
    return crc
