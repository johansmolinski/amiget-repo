# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from amiget_repo.cli import build_parser, main

VEC = Path(__file__).resolve().parents[1] / "specs" / "vectors"
COMMANDS = [
    "init",
    "validate",
    "lint",
    "build",
    "keygen",
    "sign",
    "verify",
    "publish",
    "serve",
    "agix-dump",
    "inspect-archive",
    "import-aminet",
    "import-whdload",
    "gen-vectors",
    "testrepo",
]


def test_help_lists_all_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for c in COMMANDS:
        assert c in out
    for c in COMMANDS:
        with pytest.raises(SystemExit):
            main([c, "--help"])
        assert "usage:" in capsys.readouterr().out


def test_agix_dump_matches_vector() -> None:
    cmd = [sys.executable, "-m", "amiget_repo.cli", "agix-dump"]
    r = subprocess.run([*cmd, str(VEC / "agix" / "sample.agix")], capture_output=True)
    assert r.returncode == 0
    assert r.stdout == (VEC / "agix" / "sample.dump.txt").read_bytes()
    r = subprocess.run(
        [*cmd, str(VEC / "agix" / "malformed" / "bad-magic.agix")], capture_output=True
    )
    assert r.returncode == 1 and b"MAGIC" in r.stderr


def test_gen_vectors_reproducible(tmp_path: Path) -> None:
    import shutil

    shutil.copytree(VEC / "agix" / "packages", tmp_path / "agix" / "packages")
    assert main(["gen-vectors", "--out", str(tmp_path)]) == 0
    for p in sorted(tmp_path.rglob("*")):
        if p.is_file():
            rel = p.relative_to(tmp_path)
            assert (VEC / rel).read_bytes() == p.read_bytes(), rel


def test_full_cli_workflow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    t = tmp_path / "t"
    assert main(["testrepo", "--out", str(t), "--base-url", "http://127.0.0.1:8080/"]) == 0
    key = tmp_path / "keys" / "dev.key"
    assert main(["keygen", "--out", str(key)]) == 0
    out = capsys.readouterr().out
    pub = re.search(r"public key:\s+(ed25519:[0-9a-f]{64})", out).group(1)  # type: ignore[union-attr]
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    assert main(["--root", str(t), "validate"]) == 0
    assert main(["--root", str(t), "lint"]) == 0
    repo = t / "repo"
    assert (
        main(
            [
                "--root",
                str(t),
                "build",
                "--out",
                str(repo),
                "--created",
                "2026-11-28T12:00:00Z",
                "--verify-sources",
                "--mirror-dir",
                str(t / "upstream"),
            ]
        )
        == 0
    )
    assert "UNSIGNED" in capsys.readouterr().out
    assert main(["verify", str(repo), "--key", pub]) == 1
    assert main(["sign", str(repo), "--key", str(key)]) == 0
    assert main(["verify", str(repo), "--key", pub, "--repository", "org.amiget.test"]) == 0
    assert main(["verify", str(repo), "--key", pub, "--last-sequence", "2"]) == 1
    pubdir = tmp_path / "public"
    assert main(["publish", str(repo), str(pubdir), "--key", pub]) == 0
    assert (pubdir / "release.sig").is_file()
    capsys.readouterr()
    assert main(["inspect-archive", str(t / "user-archives" / "TestGame_v1.0_0001.lha")]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["whdload_slaves"][0]["slave"]["version"] == 17


def test_keygen_default_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    r = subprocess.run(
        [sys.executable, "-m", "amiget_repo.cli", "keygen", "--name", "ci"],
        capture_output=True,
        text=True,
        env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "cfg")},
    )
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "cfg" / "amiget-repo" / "keys" / "ci.key").is_file()
    r2 = subprocess.run(
        [sys.executable, "-m", "amiget_repo.cli", "keygen", "--name", "ci"],
        capture_output=True,
        text=True,
        env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "cfg")},
    )
    assert r2.returncode == 1  # never overwrites silently


def test_init(tmp_path: Path) -> None:
    assert main(["--root", str(tmp_path / "r"), "init", "--repository", "org.example.repo"]) == 0
    cfg = json.loads((tmp_path / "r" / "amiget-repo.json").read_text())
    assert cfg["repository"] == "org.example.repo"
    assert main(["--root", str(tmp_path / "r"), "init", "--repository", "org.example.repo"]) == 1


def test_serve_refuses_remote_bind() -> None:
    assert main(["serve", ".", "--bind", "0.0.0.0"]) == 2


def test_serve_subprocess(tmp_path: Path) -> None:
    (tmp_path / "release").write_text("amiget-release: 1\n")
    p = subprocess.Popen(
        [sys.executable, "-m", "amiget_repo.cli", "serve", str(tmp_path), "--port", "0"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert p.stdout is not None
        line = p.stdout.readline()
        port = int(re.search(r":(\d+)/", line).group(1))  # type: ignore[union-attr]
        assert "127.0.0.1" in line
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/release", timeout=10) as r:
            assert r.read() == b"amiget-release: 1\n"
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_parser_builds() -> None:
    assert build_parser().prog == "amiget-repo"
