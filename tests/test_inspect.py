# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import io
import struct
import zipfile
from pathlib import Path

import pytest

from amiget_repo.archive.hunk import (
    HUNK_CODE,
    HUNK_END,
    HUNK_HEADER,
    HUNK_RELOC32,
    HunkError,
    build_hunk_file,
    build_slave,
    find_ver_strings,
    first_code_hunk,
    parse_slave,
)
from amiget_repo.archive.inspect import (
    ArchiveError,
    Limits,
    classify_path,
    inspect_archive,
    safe_extract,
)
from amiget_repo.archive.lha import LhaEntry, write_lha
from amiget_repo.testrepo import exe, library


def test_slave_parse() -> None:
    s = parse_slave(build_slave(17, "Test Game", "(c) nobody", "info text", "data", flags=0x30))
    assert (s.version, s.name, s.copy, s.info, s.current_dir) == (
        17,
        "Test Game",
        "(c) nobody",
        "info text",
        "data",
    )
    assert s.advisory == {"requires_68020": True, "requires_aga": True}
    assert s.kick_name is None and s.kick_size == 0


def test_slave_old_version_fields_unknown() -> None:
    s = parse_slave(build_slave(9, "N", "C", "I"))
    assert s.name is None and s.config is None and s.exp_mem is not None


def test_slave_out_of_range_string_is_unknown() -> None:
    raw = bytearray(build_slave(17, "Name", "C", "I"))
    code_start = len(raw) - len(first_code_hunk(bytes(raw))) - 4
    struct.pack_into(">H", raw, code_start + 36, 0xFFF0)  # ws_name points outside the hunk
    assert parse_slave(bytes(raw)).name is None


def test_first_code_hunk_skips_other_hunks() -> None:
    code = b"\x4e\x75\x00\x00"
    data = struct.pack(">IIIII", HUNK_HEADER, 0, 2, 0, 1) + struct.pack(">II", 1, 1)
    data += struct.pack(">I", HUNK_RELOC32) + struct.pack(
        ">IIII", 1, 0, 0, 0
    )  # reloc block then terminator
    data += struct.pack(">II", HUNK_CODE, 1) + code + struct.pack(">I", HUNK_END)
    assert first_code_hunk(data) == code


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\x00\x00\x03\xf3",
        b"\x00\x00\x03\xe7" + b"\x00" * 20,
        struct.pack(">IIIII", HUNK_HEADER, 0, 1, 0, 0)
        + struct.pack(">I", 1)
        + struct.pack(">II", HUNK_CODE, 1000),
    ],
)
def test_hunk_errors(bad: bytes) -> None:
    with pytest.raises(HunkError):
        first_code_hunk(bad)


def test_not_a_slave() -> None:
    with pytest.raises(HunkError):
        parse_slave(build_hunk_file(b"\x70\x00\x4e\x75"))


def test_ver_strings() -> None:
    assert find_ver_strings(exe("Hello", "1.2")) == ["$VER: Hello 1.2 (28.11.2026)"]
    assert find_ver_strings(b"no version") == []


def test_classify_path() -> None:
    assert classify_path("Dir/file") == []
    assert "absolute-or-parent" in classify_path("/etc/passwd")
    assert "volume" in classify_path("DH0:s/startup-sequence")
    assert "parent-reference" in classify_path("a/../../b")
    assert "amigados-parent" in classify_path("a//b")
    assert "control-characters" in classify_path("a\x01b")


def make_archive() -> bytes:
    slave = build_slave(17, "Test Game", "c", "i")
    install = b'(welcome)\n(set @default-dest (askdir (prompt "Where?") (help @askdir-help)))\n(copyfiles (source "x"))\n'
    return write_lha(
        [
            LhaEntry("Tool", None, "-lhd-", 1),
            LhaEntry("Tool/C/Tool", exe("Tool", "2.1"), "-lh5-", 1),
            LhaEntry("Tool/Libs/tool.library", library("tool.library", "2.1"), "-lh5-", 1),
            LhaEntry("Tool/ReadMe", b"Read me first\n", "-lh0-", 1),
            LhaEntry("Tool/Tool.readme", b"Short: a tool\n", "-lh0-", 1),
            LhaEntry("Tool/Install", install, "-lh5-", 1),
            LhaEntry("Tool/Install.info", b"\xe3\x10icon", "-lh0-", 1),
            LhaEntry("Tool/Game.slave", slave, "-lh5-", 2),
            LhaEntry("Tool/C/tool", b"case collision", "-lh0-", 1),
            LhaEntry("../evil", b"x", "-lh0-", 0),
            LhaEntry("DH0:s/startup-sequence", b"x", "-lh0-", 0),
        ]
    )


def test_inspect_lha() -> None:
    r = inspect_archive(make_archive(), "tool.lha")
    assert r["type"] == "lha" and r["format"] == "amiget-archive-inspection/1"
    assert len(r["sha256"]) == 64
    paths = {e["path"]: e for e in r["entries"]}
    assert paths["Tool/C/Tool"]["hunk"] is True and paths["Tool/C/Tool"]["ver"] == [
        "$VER: Tool 2.1 (28.11.2026)"
    ]
    assert all(len(e["sha256"]) == 64 for e in r["entries"] if e["type"] == "file")
    assert [x["path"] for x in r["executables"]] == ["Tool/C/Tool"]
    assert [x["path"] for x in r["libraries"]] == ["Tool/Libs/tool.library"]
    assert {x["path"] for x in r["readmes"]} == {"Tool/ReadMe", "Tool/Tool.readme"}
    assert (
        r["installer_scripts"][0]["path"] == "Tool/Install"
        and r["installer_scripts"][0]["installer_script"]
    )
    assert r["whdload_slaves"][0]["slave"]["name"] == "Test Game"
    assert r["icons"] == ["Tool/Install.info"]
    flagged = {u["path"]: u["flags"] for u in r["unsafe_paths"]}
    assert (
        "parent-reference" in flagged["../evil"] and "volume" in flagged["DH0:s/startup-sequence"]
    )
    assert any("collision" in w for w in r["warnings"])
    assert "Tool" in r["tree"] and "C" in r["tree"]["Tool"]
    assert paths["Tool/C/Tool"]["attributes"]["amiga_protection"] == "----rwed"


def test_inspect_zip() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Pkg/C/Prog", exe("Prog", "1.0"))
        z.writestr("Pkg/README.txt", "hello")
    r = inspect_archive(buf.getvalue(), "p.zip")
    assert r["type"] == "zip"
    assert [x["path"] for x in r["executables"]] == ["Pkg/C/Prog"]
    assert r["readmes"][0]["excerpt"] == "hello"


def test_inspect_limits_and_garbage() -> None:
    big = write_lha([LhaEntry("big", b"\x00" * 200000, "-lh5-", 1)])
    with pytest.raises(ArchiveError):
        inspect_archive(big, "b.lha", Limits(max_total=1000))
    with pytest.raises(ArchiveError):
        inspect_archive(big, "b.lha", Limits(max_archive=10))
    r = inspect_archive(big, "b.lha", Limits(max_entry=1000))
    assert "error" in r["entries"][0]
    with pytest.raises(ArchiveError):
        inspect_archive(b"\x20\x00-lh5-" + b"\xff" * 30, "bad.lha")
    with pytest.raises(ArchiveError):
        inspect_archive(b"PK\x03\x04garbage", "bad.zip")
    single = inspect_archive(exe("X", "1.0"), "X")
    assert single["type"] == "file" and single["single_file"]["hunk"]


def test_safe_extract(tmp_path: Path) -> None:
    dest = tmp_path / "x"
    dest.mkdir()
    done = safe_extract(make_archive(), dest)
    assert "Tool/C/Tool" in done
    assert "../evil" not in done and not (tmp_path / "evil").exists()
    assert not any("DH0" in p for p in done)
    with pytest.raises(ArchiveError):
        safe_extract(make_archive(), dest)  # not empty
