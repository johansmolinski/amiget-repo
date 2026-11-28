# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import random
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from amiget_repo.archive.crc16 import crc16
from amiget_repo.archive.lha import (
    LhaEntry,
    LhaError,
    amiga_protection_string,
    iter_headers,
    read_lha,
    write_lha,
)
from amiget_repo.archive.lzh import LzhError, decode, encode_lh5

rng = random.Random(42)
PAYLOAD = {
    "Dir/A.txt": b"hello amiga\n" * 300,
    "Dir/Sub/B.bin": bytes(rng.randrange(256) for _ in range(5000)),
    "C.txt": b"x",
    "Dir/Empty": b"",
    "Big.dat": b"The quick brown fox " * 4000 + bytes(rng.randrange(256) for _ in range(30000)),
    "Runs.dat": b"\x00" * 70000 + b"\xff" * 3,
}


def archive(level: int, method: str) -> bytes:
    entries = []
    if level > 0:
        entries.append(LhaEntry("Dir", None, "-lhd-", level))
    for p, d in PAYLOAD.items():
        entries.append(
            LhaEntry(
                p,
                d,
                method,
                level,
                comment="file comment" if p == "C.txt" else None,
                attributes=0x05 if p == "C.txt" else 0,
            )
        )
    return write_lha(entries)


def test_crc16_check_value() -> None:
    assert crc16(b"123456789") == 0xBB3D


@pytest.mark.parametrize(
    "data",
    [
        b"a",
        b"ab" * 5,
        bytes(range(256)) * 40,
        b"\x00" * 100000,
        bytes(rng.randrange(256) for _ in range(20000)),
        bytes(rng.choice(b"abcd") for _ in range(200000)),
    ],
)
def test_lh5_codec_roundtrip(data: bytes) -> None:
    assert decode(encode_lh5(data), len(data), "-lh5-") == data


def test_lh5_multiple_blocks() -> None:
    data = bytes(rng.choice(b"abcdefgh") for _ in range(50000))
    assert decode(encode_lh5(data, block_tokens=1000), len(data), "-lh5-") == data


@pytest.mark.parametrize("level", [0, 1, 2])
@pytest.mark.parametrize("method", ["-lh0-", "-lh5-"])
def test_reader_roundtrip(level: int, method: str) -> None:
    data = archive(level, method)
    got = read_lha(data)
    files = {m.path: c for m, c, e in got if not m.is_dir}
    assert files == PAYLOAD
    assert all(e is None for _, _, e in got)
    c = next(m for m, _, _ in got if m.path == "C.txt")
    assert c.comment == "file comment"
    if level == 1:
        assert c.amiga_protection == "----r-e-"  # bits 0 (d) and 2 (w) set = forbidden
        assert c.os_id == "A"
    if level > 0:
        assert any(m.is_dir and m.path == "Dir" for m, _, _ in got)


def test_protection_string() -> None:
    assert amiga_protection_string(0x00) == "----rwed"
    assert amiga_protection_string(0x0F) == "--------"
    assert amiga_protection_string(0x40) == "-s--rwed"


def test_level2_header_crc_checked() -> None:
    data = bytearray(archive(2, "-lh0-"))
    # flip a byte inside the first header's filename extension
    first = next(iter_headers(bytes(data)))
    data[first.data_offset - 3] ^= 0x20
    with pytest.raises(LhaError):
        list(iter_headers(bytes(data)))


def test_level0_header_checksum_checked() -> None:
    data = bytearray(archive(0, "-lh0-"))
    data[10] ^= 1
    with pytest.raises(LhaError, match="checksum"):
        read_lha(bytes(data))


def test_data_crc_mismatch_reported() -> None:
    data = bytearray(archive(1, "-lh0-"))
    m = [m for m in iter_headers(bytes(data)) if m.path == "Dir/A.txt"][0]
    data[m.data_offset + 5] ^= 0xFF
    got = {mm.path: e for mm, _, e in read_lha(bytes(data))}
    assert got["Dir/A.txt"] and "CRC" in got["Dir/A.txt"]
    assert got["Big.dat"] is None


def test_truncated_archive() -> None:
    data = archive(1, "-lh5-")
    with pytest.raises(LhaError):
        read_lha(data[: len(data) // 2])


def test_corrupt_compressed_stream_is_contained() -> None:
    data = bytearray(archive(1, "-lh5-"))
    m = [m for m in iter_headers(bytes(data)) if m.path == "Big.dat"][0]
    for i in range(m.data_offset, m.data_offset + 40):
        data[i] ^= 0x5A
    got = {mm.path: e for mm, _, e in read_lha(bytes(data))}
    assert got["Big.dat"] is not None  # error string, no exception, no hang


def test_unsupported_method_rejected_explicitly() -> None:
    data = bytearray(write_lha([LhaEntry("x.txt", b"hello world", "-lh0-", 1)]))
    data[2:7] = b"-lh1-"
    data[1] = sum(data[2 : 2 + data[0]]) & 0xFF
    (m, content, err) = read_lha(bytes(data))[0]
    assert content is None and err and "unsupported" in err and "-lh1-" in err


def test_size_limit() -> None:
    data = write_lha([LhaEntry("big", b"\x00" * 100000, "-lh5-", 1)])
    (_, content, err) = read_lha(data, max_entry=1000)[0]
    assert content is None and "limit" in (err or "")
    with pytest.raises(LhaError):
        read_lha(data, max_total=1000)


def test_decoder_rejects_garbage() -> None:
    with pytest.raises(LzhError):
        decode(b"\xff" * 64, 1000, "-lh5-")
    with pytest.raises(LzhError):
        decode(b"", 10, "-lh9-")


def test_level2_no_zero_first_byte() -> None:
    # A header whose size is a multiple of 256 gets one pad byte so it never starts with 0x00.
    for n in range(150, 260):
        data = write_lha([LhaEntry("a" * n, b"z", "-lh0-", 2)])
        assert data[0] != 0
        assert read_lha(data)[0][1] == b"z"


lha_bin = shutil.which("lha")


@pytest.mark.skipif(lha_bin is None, reason="lhasa 'lha' not installed")
@pytest.mark.parametrize("level", [0, 1, 2])
@pytest.mark.parametrize("method", ["-lh0-", "-lh5-"])
def test_lhasa_extracts_our_archives(tmp_path: Path, level: int, method: str) -> None:
    arc = tmp_path / "t.lha"
    arc.write_bytes(archive(level, method))
    out = tmp_path / "x"
    out.mkdir()
    r = subprocess.run([lha_bin, "xq", str(arc)], cwd=out, capture_output=True)
    assert r.returncode == 0, r.stderr
    t = subprocess.run([lha_bin, "t", str(arc)], capture_output=True, text=True)
    assert t.returncode == 0
    for p, d in PAYLOAD.items():
        assert (out / p).read_bytes() == d


jlha_bin = shutil.which("jlha")


@pytest.mark.skipif(jlha_bin is None, reason="jlha not installed")
def test_read_jlha_created_archive(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "Dir").mkdir(parents=True)
    (src / "Dir" / "A.txt").write_bytes(PAYLOAD["Dir/A.txt"])
    (src / "Big.dat").write_bytes(PAYLOAD["Big.dat"])
    arc = tmp_path / "j.lzh"
    r = subprocess.run(
        [jlha_bin, "a", str(arc), "Dir/A.txt", "Big.dat"], cwd=src, capture_output=True, timeout=120
    )
    if r.returncode != 0 or not arc.exists():
        pytest.skip(f"jlha could not create an archive: {r.stderr[:200]!r}")
    got = {m.path: (c, e, m.method) for m, c, e in read_lha(arc.read_bytes()) if not m.is_dir}
    assert got["Dir/A.txt"][0] == PAYLOAD["Dir/A.txt"]
    assert got["Big.dat"][0] == PAYLOAD["Big.dat"]
    assert any(v[2] in ("-lh5-", "-lh6-", "-lh7-") for v in got.values())


def test_self_extracting_stub_skipped() -> None:
    data = b"\x00\x00\x03\xf3" + b"stub" * 50 + archive(1, "-lh5-")
    files = {m.path: c for m, c, _ in read_lha(data) if not m.is_dir}
    assert files == PAYLOAD


def test_level1_extended_header_bounds() -> None:
    data = bytearray(write_lha([LhaEntry("Dir/x", b"abc", "-lh0-", 1)]))
    hsize = data[0]
    struct.pack_into("<H", data, hsize, 0xFFF0)  # first extended header size, absurd
    data[1] = sum(data[2 : hsize + 2]) & 0xFF
    with pytest.raises(LhaError):
        read_lha(bytes(data))
