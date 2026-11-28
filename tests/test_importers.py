# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from amiget_repo.archive.inspect import inspect_archive
from amiget_repo.archive.lha import LhaEntry, write_lha
from amiget_repo.importers.aminet import (
    draft_manifest,
    guess_requirements,
    normalize_version,
    parse_index,
    parse_readme,
)
from amiget_repo.importers.http import PoliteFetcher, RobotsRules
from amiget_repo.importers.whdload import (
    game_manifest,
    package_name,
    parse_download_page,
    parse_listing,
    run_import,
)
from amiget_repo.manifest import validate_manifest
from amiget_repo.testrepo import exe

FIX = Path(__file__).parent / "fixtures"


def test_parse_readme() -> None:
    r = parse_readme((FIX / "aminet" / "MiniTool.readme").read_text())
    assert r.headers["short"].startswith("Tiny synthetic")
    assert r.headers["version"] == "1.4b"
    assert r.headers["requires"] == "MUI 3.8, 68020+ CPU, reqtools.library"
    assert r.headers["distribution"] == "Freeware"
    assert r.body.startswith("MiniTool prints things.")


def test_parse_index() -> None:
    es = parse_index((FIX / "aminet" / "RECENT").read_text())
    assert [e.path for e in es] == [
        "util/cli/MiniTool.lha",
        "game/shoot/some-very-long-archive-name-v2.lha",
        "game/demo/OddGame.zip",
    ]
    assert es[1].size == "1.6M" and es[1].age == "3"


def test_versions_and_requirements() -> None:
    assert normalize_version("v1.4b") == "1.4b"
    assert normalize_version("2_15 (beta)") == "2.15"
    assert normalize_version("") is None and normalize_version("??") is None
    g = guess_requirements(parse_readme((FIX / "aminet" / "MiniTool.readme").read_text()))
    assert g["requires"] == {"all": [{"os": ">= 39"}, {"cpu_feature": "isa020"}]}
    assert g["depends"] == ["mui", "reqtools"]


def test_draft_manifest_without_download() -> None:
    r = parse_readme((FIX / "aminet" / "MiniTool.readme").read_text())
    m = draft_manifest("util/cli/MiniTool.lha", r, retrieved="2026-11-28")
    res = validate_manifest(m)
    assert res.ok, res.errors
    assert m["quality"] == "draft" and "install" not in m and "sources" not in m
    assert m["id"] == "minitool" and m["version"] == "1.4b" and m["categories"] == ["util/cli"]
    assert m["license"]["redistributable"] is False
    assert m["provenance"]["source"] == "https://aminet.net/util/cli/MiniTool.readme"


def test_draft_manifest_with_archive() -> None:
    r = parse_readme((FIX / "aminet" / "MiniTool.readme").read_text())
    arc = write_lha(
        [
            LhaEntry("MiniTool/C/MiniTool", exe("MiniTool", "1.4b")),
            LhaEntry("MiniTool/ReadMe", b"hi"),
        ]
    )
    info = inspect_archive(arc, "MiniTool.lha")
    m = draft_manifest(
        "util/cli/MiniTool.lha", r, archive=arc, inspection=info, retrieved="2026-11-28"
    )
    assert validate_manifest(m).ok
    assert m["sources"][0]["size"] == len(arc) and len(m["sources"][0]["sha256"]) == 64
    assert "install" not in m  # never installable automatically
    x = m["x-amiget-import"]
    assert x["suggested_install"] == [
        {"op": "copy", "source": "main", "from": "MiniTool/C/MiniTool", "to": "C:"}
    ]
    assert x["inspection"]["executables"] == ["MiniTool/C/MiniTool"]


def test_draft_unknown_version() -> None:
    m = draft_manifest("util/misc/x.lha", parse_readme("Short: x\n\nbody"), retrieved="2026-11-28")
    assert m["version"] == "0" and "version unknown" in m["x-amiget-import"]["todo"][0]
    assert validate_manifest(m).ok


def test_whdload_download_page() -> None:
    assert parse_download_page((FIX / "whdload" / "download.html").read_text()) == [
        "games/A0-Ak.html",
        "games/Z.html",
    ]


def test_whdload_listing() -> None:
    es = parse_listing(
        (FIX / "whdload" / "Z.html").read_text(), "https://www.whdload.de/games/Z.html"
    )
    assert [e.install_name for e in es] == ["ZapGame", "ZoomZoom2+", "ZoomZoom2", "ZapGame"]
    z = es[0]
    assert (z.title, z.size, z.date, z.authors, z.hol, z.lemon) == (
        "Zap Game",
        44342,
        "2020-03-10",
        ["Ann Author"],
        "1619",
        "1162",
    )
    assert z.archive == "https://www.whdload.de/games/ZapGame.lha"
    assert (
        es[1].title == "Zoom & Zoom 2+"
        and es[1].authors == ["Bob One", "Carol Two"]
        and es[1].hol is None
    )
    assert es[2].size is None and es[2].date is None and es[2].hol is None
    assert package_name("ZoomZoom2+") == "zoomzoom2+" != package_name("ZoomZoom2")


def test_whdload_manifest_only_facts() -> None:
    es = parse_listing(
        (FIX / "whdload" / "Z.html").read_text(), "https://www.whdload.de/games/Z.html"
    )
    m = game_manifest(es[0], "2026-11-28")
    assert validate_manifest(m).ok
    g = m["game"]
    assert set(g) == {"title", "whdload", "ids", "data", "provenance"}  # nothing guessed
    assert g["ids"] == {"whdload": "ZapGame", "hol": "1619", "lemon": "1162"}
    assert m["quality"] == "discovered" and m["version"] == "2020.03.10" and m["categories"] == []
    assert "sources" not in m and "install" not in m
    m2 = game_manifest(es[2], "2026-11-28")
    assert m2["version"] == "0" and validate_manifest(m2).ok


def test_whdload_run_import_offline(tmp_path: Path) -> None:
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "Z.html").write_text((FIX / "whdload" / "Z.html").read_text())
    root = tmp_path / "repo"
    (root / "packages" / "games").mkdir(parents=True)
    ns = argparse.Namespace(
        root=str(root),
        out=None,
        cache=str(tmp_path / "cache"),
        base_url="https://www.whdload.de",
        delay=1.0,
        pages=None,
        from_dir=str(pages),
        fetch_installs=None,
        offline=True,
    )
    assert run_import(ns) == 0
    files = sorted(p.name for p in (root / "packages/games/_imported").iterdir())
    assert files == ["zapgame.json", "zoomzoom2+.json", "zoomzoom2.json"]
    # overlay wins field by field at build time
    (root / "packages/games/zapgame.json").write_text(
        json.dumps({"game": {"year": 1990, "genres": ["action"]}})
    )
    from amiget_repo.build import load_definitions

    d = {x.path.name: x.data for x in load_definitions(root / "packages")}
    assert (
        d["zapgame.json"]["game"]["year"] == 1990
        and d["zapgame.json"]["game"]["title"] == "Zap Game"
    )
    assert validate_manifest(d["zapgame.json"]).ok


def test_robots_rules() -> None:
    txt = (
        "User-Agent: *\nDisallow: /cgi-bin/\nDisallow: /games/all.html\nDisallow: /*.lha$\n"
        "Allow: /games/special.lha\n\nUser-agent: badbot\nDisallow: /\n"
    )
    r = RobotsRules.parse(txt)
    assert r.allowed("/games/Z.html")
    assert not r.allowed("/games/all.html")
    assert not r.allowed("/games/Zeewolf.lha")
    assert r.allowed("/games/Zeewolf.lha.html")
    assert r.allowed("/games/special.lha")
    assert not r.allowed("/cgi-bin/x")
    assert not RobotsRules.parse(txt, agent="BadBot/1.0").allowed("/x")
    assert RobotsRules.parse("").allowed("/anything")


def test_fetcher_cache_and_policy(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        PoliteFetcher(tmp_path, delay=0.5)
    f = PoliteFetcher(tmp_path, delay=1.0, offline=True)
    url = "https://example.invalid/robots.txt"
    cp = f._cache_path(url)
    cp.parent.mkdir(parents=True)
    cp.write_bytes(b"User-agent: *\nDisallow: /private/\n")
    cp.with_suffix(".json").write_text(json.dumps({"status": 200}))
    assert not f.allowed("https://example.invalid/private/x")
    assert f.allowed("https://example.invalid/public")
    assert f.requests == 0 and f.cache_hits == 1
    assert "amiget-repo/" in f.user_agent and "@" not in f.user_agent
