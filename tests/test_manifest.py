# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from amiget_repo.canonjson import JsonError, canonical_bytes, loads_strict
from amiget_repo.manifest import validate_manifest
from amiget_repo.paths import PathError, check_pattern, parse_destination

from .helpers import BASE, manifest


def errors(m: Any) -> list[str]:
    return [str(e) for e in validate_manifest(m).errors]


def test_base_valid() -> None:
    r = validate_manifest(BASE)
    assert r.ok, r.errors
    assert not r.warnings


def test_spec_example_is_valid() -> None:
    # SPEC-001 §11 example (with a real digest)
    m = manifest(quality=None)
    r = validate_manifest(m)
    assert r.ok
    assert any("quality" in str(w) for w in r.warnings)


def test_duplicate_keys_rejected() -> None:
    with pytest.raises(JsonError):
        loads_strict('{"a": 1, "a": 2}')
    with pytest.raises(JsonError):
        loads_strict('{"x": {"b": 1, "b": 1}}')


def test_strict_json_limits() -> None:
    with pytest.raises(JsonError):
        loads_strict("[" * 40 + "]" * 40)
    with pytest.raises(JsonError):
        loads_strict(b"\xef\xbb\xbf{}")
    with pytest.raises(JsonError):
        loads_strict('{"a": NaN}')
    with pytest.raises(JsonError):
        loads_strict(b'"\\ud800"')
    with pytest.raises(JsonError):
        loads_strict(b" " * (1024 * 1024 + 1))
    loads_strict("[" * 32 + "]" * 32)


def test_canonical_bytes() -> None:
    assert canonical_bytes({"b": 1, "a": "é"}) == '{"a":"é","b":1}\n'.encode()


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"bogus": 1}, "bogus"),
        ({"format": 2}, "format"),
        ({"id": "api:bsdsocket"}, "api:"),
        ({"id": "Hello"}, "/id"),
        ({"version": "1.0_1"}, "version"),
        ({"revision": 0}, "revision"),
        ({"categories": ["Utilities"]}, "categories"),
        ({"depends": ["hellolib >= "]}, "/depends/0"),
        ({"conflicts": ["a | b"]}, "alternatives"),
        ({"provides": ["api:x >= 1"]}, "/provides/0"),
        ({"requires": {"os": ">= 37", "cpu": ["68000"]}}, "requires"),
        ({"requires": {"option": "nope", "equals": True}}, "unknown option"),
        ({"license": {"name": "x"}}, "redistributable"),
        ({"summary": "x" * 161}, "summary"),
        ({"kind": "meta"}, "meta packages"),
        ({"probes": [{"file": "C:WHDLoad"}]}, "probes are only allowed"),
        ({"game": {"title": "x", "data": "user"}}, "only packages of kind 'game'"),
    ],
)
def test_invalid_fields(change: dict, needle: str) -> None:
    errs = errors(manifest(**change))
    assert errs and any(needle in e for e in errs), errs


def test_x_keys_allowed_everywhere() -> None:
    m = manifest(**{"x-tool": {"anything": [1, 2]}})
    m["license"]["x-note"] = "ok"
    m["sources"][0]["x-mirror-note"] = 1
    m["install"][0]["x-why"] = "because"
    m["options"]["x-ui"] = {"hidden": True}
    assert validate_manifest(m).ok, errors(m)


def _with_steps(steps: list[dict]) -> dict:
    return manifest(install=steps)


@pytest.mark.parametrize(
    "step,needle",
    [
        ({"op": "run", "command": "x"}, "reserved"),
        ({"op": "whdload_install"}, "reserved"),
        ({"op": "frobnicate"}, "unknown operation"),
        ({"op": "copy", "source": "nope", "from": "a", "to": "C:"}, "unknown source"),
        ({"op": "copy", "source": "main", "from": "../x", "to": "C:"}, "segment"),
        ({"op": "copy", "source": "main", "from": "a:b", "to": "C:"}, "invalid character"),
        ({"op": "copy", "source": "main", "from": "a", "to": "DH0:x"}, "not allowed"),
        ({"op": "copy", "source": "main", "from": "a", "to": "Work:x"}, "not allowed"),
        ({"op": "copy", "source": "main", "from": "a", "to": "/C/x"}, "leading"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:a//b"}, "empty"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:a/../b"}, "segment"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:a:b"}, "invalid character"),
        ({"op": "copy", "source": "main", "from": "a", "to": "${HOME}/x"}, "unknown logical"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:${FOO}"}, "unknown variable"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:${OPT:nope}"}, "unknown option"),
        ({"op": "copy", "source": "main", "from": "a", "to": "C:${OPT:docs}"}, "bool options"),
        (
            {"op": "copy_glob", "source": "main", "from": "a", "pattern": "(a|b)", "to": "C:"},
            "metacharacter",
        ),
        ({"op": "copy_tree", "source": "main", "from": "a", "to": "C:x", "exclude": ["#x"]}, "#"),
        (
            {"op": "set_protection", "path": "C:Nope", "protection": "rwed"},
            "produced by an earlier step",
        ),
        (
            {"op": "set_protection", "path": "C:Hello", "protection": "rrwed"},
            "duplicate protection",
        ),
        ({"op": "set_comment", "path": "C:Hello", "comment": "x" * 80}, "comment"),
        (
            {
                "op": "install_config",
                "source": "main",
                "from": "a",
                "to": "ENVARC:a",
                "policy": "merge",
            },
            "policy",
        ),
        ({"op": "mkdir", "path": "C:"}, ""),
    ],
)
def test_invalid_steps(step: dict, needle: str) -> None:
    steps = copy.deepcopy(BASE["install"][:1]) + [step]
    errs = errors(_with_steps(steps))
    if step["op"] == "mkdir":
        assert not errs
        return
    assert errs and any(needle in e for e in errs), errs


def test_set_protection_under_tree_and_trailing_slash() -> None:
    steps = [
        {"op": "copy_tree", "source": "main", "from": "Game", "to": "${GAMESDIR}/Game"},
        {"op": "set_protection", "path": "${GAMESDIR}/Game/Game.slave", "protection": "rwd"},
        {"op": "copy", "source": "main", "from": "x/Tool", "to": "C:Sub/"},
        {"op": "set_comment", "path": "c:sub/tool", "comment": "case-insensitive match"},
        {"op": "copy", "source": "main", "from": "x/Lib", "to": "LIBS:my.library"},
        {"op": "set_protection", "path": "LIBS:MY.LIBRARY", "protection": ""},
    ]
    assert validate_manifest(_with_steps(steps)).ok, errors(_with_steps(steps))


def test_set_protection_must_follow() -> None:
    steps = [
        {"op": "set_protection", "path": "C:Hello", "protection": "rwed"},
        {"op": "copy", "source": "main", "from": "HelloTool/C/Hello", "to": "C:"},
    ]
    assert any("earlier step" in e for e in errors(_with_steps(steps)))


def test_when_rule_for_conditional_sources() -> None:
    m = manifest(
        variants=[{"id": "020", "when": {"cpu_feature": "isa020"}}, {"id": "000"}],
        sources=[dict(BASE["sources"][0], id="s020", when={"variant": "020"})],
        install=[{"op": "copy", "source": "s020", "from": "a", "to": "C:"}],
    )
    assert any("SPEC-001 §7" in e for e in errors(m))
    m["install"][0]["when"] = {"variant": "020"}
    assert validate_manifest(m).ok
    m["install"][0]["when"] = {"all": [{"option": "docs", "equals": True}, {"variant": "020"}]}
    assert validate_manifest(m).ok
    m["install"][0]["when"] = {"any": [{"variant": "020"}]}
    assert not validate_manifest(m).ok
    m["install"][0]["when"] = {"variant": "060"}
    assert any("unknown variant" in e for e in errors(m))


def test_variants() -> None:
    m = manifest(variants=[{"id": "020", "when": {"variant": "000"}}, {"id": "020"}])
    errs = errors(m)
    assert any("duplicate variant" in e for e in errs)
    assert any("not allowed in variant" in e for e in errs)
    m = manifest(variants=[{"id": "020", "when": {"cpu_feature": "isa020"}}])
    r = validate_manifest(m)
    assert r.ok and any("fallback" in str(w) for w in r.warnings)


def test_options() -> None:
    docs = {"type": "bool", "default": True}
    assert not validate_manifest(
        manifest(
            options={"docs": docs, "lang": {"type": "enum", "values": ["en"], "default": "de"}}
        )
    ).ok
    assert not validate_manifest(
        manifest(options={"docs": docs, "name": {"type": "string", "default": "a/b"}})
    ).ok
    assert not validate_manifest(manifest(options={"docs": {"type": "bool"}})).ok
    ok = manifest(
        options={"docs": docs, "lang": {"type": "enum", "values": ["en", "de"], "default": "de"}}
    )
    assert validate_manifest(ok).ok, errors(ok)
    m = manifest(
        options={"docs": docs, "lang": {"type": "enum", "values": ["en", "a/b"], "default": "en"}},
        install=[{"op": "copy", "source": "main", "from": "a", "to": "${DOCDIR}/${OPT:lang}"}],
    )
    assert any("not a valid path segment" in e for e in errors(m))


def test_sources() -> None:
    s = dict(BASE["sources"][0])
    del s["sha256"]
    assert not validate_manifest(manifest(sources=[s])).ok
    repo = {
        "id": "main",
        "kind": "repo",
        "path": "artifacts/ab/" + "ab" * 32,
        "size": 1,
        "sha256": "ab" * 32,
        "archive": "lha",
    }
    assert validate_manifest(manifest(sources=[repo])).ok
    m = manifest(sources=[repo], license={"name": "Commercial", "redistributable": False})
    assert any("redistributable" in e for e in errors(m))
    user = {
        "id": "main",
        "kind": "user",
        "archive": "lha",
        "urls": ["http://x/y"],
        "match": {"filename": ["*.lha"]},
    }
    assert not validate_manifest(manifest(sources=[user])).ok
    user = {"id": "main", "kind": "user", "archive": "dir", "match": {"filename": ["Foo(1)*.lha"]}}
    assert any("metacharacter" in e for e in errors(manifest(sources=[user])))
    dup = [dict(BASE["sources"][0]), dict(BASE["sources"][0])]
    assert any("duplicate source" in e for e in errors(manifest(sources=dup)))
    assert not validate_manifest(manifest(sources=[dict(BASE["sources"][0], kind="ftp")])).ok


def test_external_and_meta() -> None:
    ext = manifest(
        kind="external",
        sources=None,
        install=None,
        probes=[{"file": "LIBS:bsdsocket.library", "version": ">= 4.0"}],
    )
    assert validate_manifest(ext).ok, errors(ext)
    assert not validate_manifest(manifest(kind="external", sources=None, install=None)).ok
    bad = manifest(
        kind="external", sources=None, install=None, probes=[{"file": "LIBS:x", "version": "4.0"}]
    )
    assert not validate_manifest(bad).ok
    meta = manifest(kind="meta", sources=None, install=None)
    assert validate_manifest(meta).ok


GAME = {
    "title": "Turrican II",
    "alt_titles": ["Turrican 2"],
    "year": 1991,
    "genres": ["action", "platform"],
    "languages": ["en"],
    "chipset": ["ocs"],
    "players": {"max": 1},
    "controls": ["joystick"],
    "hardware": {"chip_ram_kib": 512, "cpu_features": []},
    "whdload": {
        "install_name": "Turrican2",
        "min_version": 10,
        "slaves": [{"path": "Turrican2/Turrican2.slave", "version": 1.3, "datasets": ["v1"]}],
    },
    "ids": {"whdload": "Turrican2", "title": "turrican2"},
    "data": "user",
    "editions": [
        {
            "id": "ocs-en",
            "datasets": [
                {"id": "v1", "fingerprints": [{"path": "Turrican2/data/disk.1", "size": 901120}]}
            ],
        }
    ],
    "provenance": {"importer": "whdload"},
}


def game_manifest(**g: Any) -> dict:
    game = dict(GAME, **g)
    return manifest(
        id="game:turrican2",
        kind="game",
        game=game,
        depends=["whdload >= 10"],
        sources=[
            {
                "id": "game",
                "kind": "user",
                "archive": "lha",
                "match": {
                    "filename": ["Turrican2*.lha"],
                    "contains": ["Turrican2/Turrican2.slave"],
                    "slave": {"path": "Turrican2/Turrican2.slave", "sha256": ["cd" * 32]},
                    "dataset": "v1",
                },
            }
        ],
        install=[
            {
                "op": "copy_tree",
                "source": "game",
                "from": "Turrican2",
                "to": "${GAMESDIR}/Turrican2",
            }
        ],
        options=None,
    )


def test_game_object() -> None:
    m = game_manifest()
    assert validate_manifest(m).ok, errors(m)
    assert not validate_manifest(manifest(id="game:x", kind="game")).ok  # game object missing
    assert any("ISO 639-1" in e for e in errors(game_manifest(languages=["xx"])))
    assert not validate_manifest(game_manifest(chipset=["vga"])).ok
    assert not validate_manifest(game_manifest(data="maybe")).ok
    assert not validate_manifest(game_manifest(title=None)).ok
    assert not validate_manifest(game_manifest(unknown_field=1)).ok
    r = validate_manifest(game_manifest(genres=["dungeon-crawler"]))
    assert r.ok and any("genre" in str(w) for w in r.warnings)
    bad = copy.deepcopy(GAME["whdload"])
    bad["slaves"][0]["datasets"] = ["v9"]
    assert any("unknown data set" in e for e in errors(game_manifest(whdload=bad)))
    assert not validate_manifest(game_manifest(ids={"Bad-Key": "x"})).ok


def test_game_unknown_fields_omitted_is_valid() -> None:
    m = game_manifest()
    m["game"] = {"title": "Minimal", "data": "none"}
    del m["sources"][0]["match"]["dataset"]
    assert validate_manifest(m).ok


def test_paths_module() -> None:
    assert parse_destination("c:Hello").key() == parse_destination("C:HELLO").key()
    assert parse_destination("${DOCDIR}").is_bare_root()
    assert parse_destination("${DOCDIR}/").is_bare_root()
    with pytest.raises(PathError):
        parse_destination("C:/")
    with pytest.raises(PathError):
        parse_destination("C:x/")
    assert parse_destination("C:x/", allow_trailing_slash=True).trailing_slash
    for bad in ["(a)", "a|b", "~x", "[ab]", "%", "'x", "#", "a/b"]:
        with pytest.raises(PathError):
            check_pattern(bad)
    check_pattern("#?.info")
    check_pattern("Turrican2*.lha")


def test_schema_file_is_valid_json_schema(repo_root) -> None:  # type: ignore[no-untyped-def]
    import jsonschema

    s = json.loads((repo_root / "schemas" / "package-manifest-1.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(s)
    assert s["$schema"].endswith("2020-12/schema")
