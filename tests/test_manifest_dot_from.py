# SPDX-License-Identifier: GPL-3.0-or-later
"""D-029: copy_tree/copy_glob accept from='.'; other ops do not."""

import json

from amiget_repo.manifest import parse_manifest_bytes


def _m(op: str, frm: str) -> bytes:
    step = {"op": op, "source": "main", "from": frm, "to": "${APPDIR}/X"}
    if op == "copy_glob":
        step["pattern"] = "#?"
    return json.dumps(
        {
            "format": 1,
            "id": "dot-test",
            "name": "Dot",
            "version": "1.0",
            "revision": 1,
            "summary": "s",
            "categories": [],
            "license": {"name": "PD", "redistributable": True},
            "sources": [
                {
                    "id": "main",
                    "kind": "url",
                    "urls": ["http://example.org/a.lha"],
                    "size": 1,
                    "sha256": "0" * 64,
                    "archive": "lha",
                }
            ],
            "install": [step],
        }
    ).encode()


def test_copy_tree_dot_allowed() -> None:
    _, res = parse_manifest_bytes(_m("copy_tree", "."))
    assert res.ok, res.errors


def test_copy_glob_dot_allowed() -> None:
    _, res = parse_manifest_bytes(_m("copy_glob", "."))
    assert res.ok, res.errors


def test_copy_dot_rejected() -> None:
    _, res = parse_manifest_bytes(_m("copy", "."))
    assert not res.ok
