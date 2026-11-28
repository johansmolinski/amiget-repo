# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from amiget_repo.agix import read_agix
from amiget_repo.archive.inspect import inspect_archive
from amiget_repo.archive.lha import read_lha
from amiget_repo.build import (
    BuildOptions,
    build_repository,
    load_config,
    load_definitions,
    merge_overlay,
)
from amiget_repo.publish import PublishError, publish, verify_repository
from amiget_repo.release import PrivateKey, parse_release, verify_signatures
from amiget_repo.testrepo import generate_testrepo

from .helpers import manifest

CREATED = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
KEY = PrivateKey(bytes(range(32)))


@pytest.fixture
def testrepo(tmp_path: Path) -> Path:
    root = tmp_path / "t"
    generate_testrepo(root, "http://127.0.0.1:8080")
    return root


def build(root: Path, out: Path, **kw) -> object:  # type: ignore[no-untyped-def]
    opts = BuildOptions(out=out, created=CREATED, cache_dir=root / ".cache", **kw)
    return build_repository(load_config(root), opts)


def tree_bytes(d: Path) -> dict[str, bytes]:
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


EXPECTED_IDS = {
    "hellolib",
    "hello-tool",
    "shared-a",
    "shared-b",
    "clash-tool",
    "declared-conflict",
    "tcp-a",
    "tcp-b",
    "netapp",
    "net-external",
    "meta-hello",
    "cycle-a",
    "cycle-b",
    "variant-tool",
    "whdload",
    "game:testgame",
    "artifact-tool",
}


def test_testrepo_end_to_end(testrepo: Path) -> None:
    out = testrepo / "repo"
    r = build(
        testrepo, out, verify_sources=True, mirror_dirs=[testrepo / "upstream"], sign_with=[KEY]
    )
    assert r.ok, r.errors
    assert r.sequence == 1 and r.releases == 20 and r.packages == 17
    rel = parse_release((out / "release").read_bytes())
    assert rel.repository == "org.amiget.test" and rel.index == "snapshots/00000001/index.agix"
    assert verify_signatures(
        (out / "release").read_bytes(), (out / "release.sig").read_bytes(), [KEY.public_raw]
    )
    assert (out / "keys" / f"{KEY.key_id}.pub").read_text().strip() == KEY.public_text()
    rep = verify_repository(out, [KEY.public_raw], expected_repository="org.amiget.test")
    assert rep.ok, rep.errors
    idx = read_agix((out / rel.index).read_bytes())
    assert {p.id for p in idx.packages()} == EXPECTED_IDS
    # layout
    assert (out / "snapshots/00000001/packages/pkg/hellolib/0-1.1-1.json").is_file()
    assert (out / "snapshots/00000001/packages/game/testgame/0-1.0-1.json").is_file()
    art = list((out / "artifacts").rglob("*"))
    assert any(p.is_file() for p in art)
    # canonical manifest JSON
    raw = (out / "snapshots/00000001/packages/pkg/hello-tool/0-1.3-1.json").read_bytes()
    obj = json.loads(raw)
    assert (
        raw
        == (
            json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode()
    )
    assert obj["depends"] == ["hellolib >= 1.1"]
    # provides / external
    assert len(idx.providers("api:bsdsocket")) == 3


def test_testrepo_archives(testrepo: Path) -> None:
    u = testrepo / "upstream"
    hl10 = {m.path: c for m, c, _ in read_lha((u / "hellolib-1.0.lha").read_bytes())}
    hl11 = {m.path: c for m, c, _ in read_lha((u / "hellolib-1.1.lha").read_bytes())}
    assert b"$VER: hello.library 1.0 (28.11.2026)" in hl10["HelloLib/Libs/hello.library"]
    assert b"$VER: hello.library 1.1 (28.11.2026)" in hl11["HelloLib/Libs/hello.library"]
    assert "HelloLib/Libs/hello-extra.library" in hl11 and "HelloLib/Docs/History.txt" not in hl11
    sa = {m.path: c for m, c, _ in read_lha((u / "shared-a-1.0.lha").read_bytes())}
    sb = {m.path: c for m, c, _ in read_lha((u / "shared-b-1.0.lha").read_bytes())}
    assert sa["SharedA/Libs/shared.library"] == sb["SharedB/Libs/shared.library"]
    ta = {m.path: c for m, c, _ in read_lha((u / "tcp-a-1.0.lha").read_bytes())}
    tb = {m.path: c for m, c, _ in read_lha((u / "tcp-b-1.0.lha").read_bytes())}
    assert ta["TcpA/Libs/bsdsocket.library"] != tb["TcpB/Libs/bsdsocket.library"]
    methods = set()
    levels = set()
    for f in u.iterdir():
        for m, _, err in read_lha(f.read_bytes()):
            assert err is None
            methods.add(m.method)
            levels.add(m.level)
    assert {"-lh0-", "-lh5-"} <= methods and levels == {0, 1, 2}
    g10 = inspect_archive((testrepo / "user-archives/TestGame_v1.0_0001.lha").read_bytes())
    g11 = inspect_archive((testrepo / "user-archives/TestGame_v1.1_0001.lha").read_bytes())
    paths = {e["path"] for e in g10["entries"]}
    assert {
        "TestGame/TestGame.slave",
        "TestGame/TestGame.info",
        "TestGame/data/disk.1",
        "TestGame/highscores",
    } <= paths
    s10 = g10["whdload_slaves"][0]
    assert s10["slave"]["version"] == 17 and s10["slave"]["name"] == "Test Game"
    d10 = {e["path"]: e.get("sha256") for e in g10["entries"]}
    d11 = {e["path"]: e.get("sha256") for e in g11["entries"]}
    changed = {p for p in d10 if d10[p] != d11[p]}
    assert changed == {"TestGame/TestGame.slave"}
    m = json.loads((testrepo / "packages/games/testgame-1.0.json").read_text())
    assert m["sources"][0]["match"]["slave"]["sha256"] == [s10["sha256"]]


def test_build_is_deterministic(testrepo: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    assert build(testrepo, a, sign_with=[KEY]).ok
    assert build(testrepo, b, sign_with=[KEY]).ok
    assert tree_bytes(a) == tree_bytes(b)
    c = tmp_path / "c"
    generate_testrepo(tmp_path / "t2", "http://127.0.0.1:8080")
    assert build(tmp_path / "t2", c, sign_with=[KEY]).ok
    assert tree_bytes(a) == tree_bytes(c)


def test_second_build_and_immutability(testrepo: Path) -> None:
    out = testrepo / "repo"
    assert build(testrepo, out).ok
    r2 = build(testrepo, out)
    assert r2.ok and r2.sequence == 2
    assert (out / "snapshots/00000001/index.agix").is_file()
    # modify a published release without bumping the revision
    p = testrepo / "packages/commands/hello-tool/hello-tool-1.2.json"
    m = json.loads(p.read_text())
    m["summary"] = "changed"
    p.write_text(json.dumps(m))
    r3 = build(testrepo, out)
    assert not r3.ok and any("already published" in e for e in r3.errors)
    m["revision"] = 2
    p.write_text(json.dumps(m))
    r4 = build(testrepo, out)
    assert r4.ok and r4.sequence == 3
    assert not build(testrepo, out, sequence=2).ok


def _write(root: Path, rel: str, obj: dict) -> None:
    p = root / "packages" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj))


@pytest.fixture
def emptyrepo(tmp_path: Path) -> Path:
    root = tmp_path / "r"
    (root / "packages").mkdir(parents=True)
    (root / "amiget-repo.json").write_text(
        json.dumps({"format": 1, "repository": "org.example.test"})
    )
    _write(root, "hellolib.json", manifest(id="hellolib", version="1.0", depends=None))
    return root


def test_duplicates_and_equal_versions(emptyrepo: Path) -> None:
    _write(emptyrepo, "a.json", manifest(version="2.4"))
    _write(emptyrepo, "b.json", manifest(version="2.4"))
    _write(emptyrepo, "c.json", manifest(version="2.04"))
    r = build(emptyrepo, emptyrepo / "out")
    assert any("duplicate release" in e for e in r.errors)
    assert any("compare equal" in e for e in r.errors)


def test_case_collision(emptyrepo: Path) -> None:
    _write(emptyrepo, "a.json", manifest(version="1.0a"))
    _write(emptyrepo, "b.json", manifest(version="1.0A", revision=2))
    r = build(emptyrepo, emptyrepo / "out")
    assert not r.ok and any("compare equal" in e or "case" in e for e in r.errors)


def test_quality_filter_and_drafts(emptyrepo: Path) -> None:
    _write(emptyrepo, "d.json", manifest(id="drafty", quality="draft", depends=None))
    _write(
        emptyrepo, "broken.json", manifest(id="broken", quality="draft", install=[{"op": "run"}])
    )
    r = build(emptyrepo, emptyrepo / "out", dry_run=True)
    assert r.ok and r.packages == 1 and len(r.excluded) == 2
    assert any("(excluded)" in w for w in r.warnings)
    _write(emptyrepo, "broken.json", manifest(id="broken", quality="draft", depends=None))
    r = build(emptyrepo, emptyrepo / "out", dry_run=True, include_drafts=True)
    assert r.ok and r.packages == 3


def test_dependency_validation(emptyrepo: Path) -> None:
    _write(
        emptyrepo,
        "x.json",
        manifest(id="x", depends=["missing >= 1", "hellolib >= 2.0 | api:none"]),
    )
    r = build(emptyrepo, emptyrepo / "out", dry_run=True)
    assert r.ok and sum("not satisfiable" in w for w in r.warnings) == 2
    r = build(emptyrepo, emptyrepo / "out", dry_run=True, strict_deps=True)
    assert not r.ok


def test_source_verification(emptyrepo: Path, tmp_path: Path) -> None:
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / "hello-tool-1.2.lha").write_bytes(b"wrong bytes")
    _write(emptyrepo, "x.json", manifest(id="x", depends=None))
    r = build(emptyrepo, emptyrepo / "out", dry_run=True, verify_sources=True, mirror_dirs=[mirror])
    assert not r.ok and any("source main" in e for e in r.errors)


def test_overlay_merge(tmp_path: Path) -> None:
    pk = tmp_path / "packages"
    (pk / "games" / "_imported").mkdir(parents=True)
    imported = {
        "id": "game:x",
        "name": "X",
        "game": {"title": "X", "data": "user", "year": 1990, "ids": {"whdload": "X"}},
        "authors": ["a"],
    }
    overlay = {"name": "X (fixed)", "game": {"year": 1991, "genres": ["action"]}, "authors": None}
    (pk / "games" / "_imported" / "x.json").write_text(json.dumps(imported))
    (pk / "games" / "x.json").write_text(json.dumps(overlay))
    defs = load_definitions(pk)
    assert len(defs) == 1
    d = defs[0].data
    assert (
        d["name"] == "X (fixed)"
        and d["game"]["year"] == 1991
        and d["game"]["ids"] == {"whdload": "X"}
    )
    assert d["game"]["genres"] == ["action"] and "authors" not in d
    assert merge_overlay({"a": [1, 2]}, {"a": [3]}) == {"a": [3]}


def test_publish(testrepo: Path, tmp_path: Path) -> None:
    out = testrepo / "repo"
    assert build(testrepo, out, sign_with=[KEY]).ok
    pub = tmp_path / "pub"
    copied = publish(out, pub, [KEY.public_raw])
    assert "release" in copied and copied[-1] == "release"
    assert verify_repository(pub, [KEY.public_raw]).ok
    assert build(testrepo, out, sign_with=[KEY]).ok  # sequence 2
    publish(out, pub, [KEY.public_raw])
    assert (pub / "snapshots/00000001").is_dir() and (pub / "snapshots/00000002").is_dir()
    assert parse_release((pub / "release").read_bytes()).sequence == 2
    # an existing snapshot file with different content is never overwritten
    victim = pub / "snapshots/00000001/index.agix"
    victim.write_bytes(b"tampered")
    with pytest.raises(PublishError):
        publish(out, pub, [KEY.public_raw])
    # unsigned or wrongly signed sources are refused when a key is required
    with pytest.raises(PublishError):
        publish(out, tmp_path / "pub2", [PrivateKey(bytes(32)).public_raw])


def test_verify_detects_tampering(testrepo: Path) -> None:
    out = testrepo / "repo"
    assert build(testrepo, out, sign_with=[KEY]).ok
    m = out / "snapshots/00000001/packages/pkg/netapp/0-1.0-1.json"
    m.write_bytes(m.read_bytes().replace(b"Net App", b"Net Ape"))
    rep = verify_repository(out, [KEY.public_raw])
    assert not rep.ok and any("digest mismatch" in e for e in rep.errors)
    rep = verify_repository(out, [KEY.public_raw], last_sequence=5)
    assert any("ROLLBACK_REJECTED" in e for e in rep.errors)


def test_unsigned_build_has_no_sig(testrepo: Path) -> None:
    out = testrepo / "repo"
    assert build(testrepo, out).ok
    assert not (out / "release.sig").exists()
    rep = verify_repository(out, [KEY.public_raw])
    assert not rep.ok


def test_repo_definitions_validate(repo_root: Path) -> None:
    """Every package definition shipped in this repository validates (drafts included)."""
    for d in load_definitions(repo_root / "packages"):
        from amiget_repo.manifest import validate_manifest

        assert d.load_error is None, d.path
        res = validate_manifest(d.data)
        assert res.ok, (d.path, res.errors)
