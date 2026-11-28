# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import copy
from typing import Any

BASE: dict[str, Any] = {
    "format": 1,
    "id": "hello-tool",
    "name": "Hello Tool",
    "version": "1.2",
    "revision": 1,
    "summary": "Prints a friendly greeting",
    "categories": ["utilities/cli"],
    "license": {"name": "Public Domain", "redistributable": True},
    "quality": "tested",
    "depends": ["hellolib >= 1.0"],
    "requires": {"os": ">= 37"},
    "options": {"docs": {"type": "bool", "default": True}},
    "sources": [
        {
            "id": "main",
            "kind": "url",
            "urls": ["http://example.org/hello-tool-1.2.lha"],
            "filename": "hello-tool-1.2.lha",
            "size": 2048,
            "sha256": "ab" * 32,
            "archive": "lha",
        }
    ],
    "install": [
        {"op": "copy", "source": "main", "from": "HelloTool/C/Hello", "to": "C:"},
        {"op": "set_protection", "path": "C:Hello", "protection": "rwed"},
        {
            "op": "copy_tree",
            "source": "main",
            "from": "HelloTool/Docs",
            "to": "${DOCDIR}/HelloTool",
            "when": {"option": "docs", "equals": True},
        },
        {
            "op": "install_config",
            "source": "main",
            "from": "HelloTool/hello.prefs",
            "to": "ENVARC:hello.prefs",
            "policy": "replace-unmodified",
        },
    ],
}


def manifest(**changes: Any) -> dict[str, Any]:
    m = copy.deepcopy(BASE)
    for k, v in changes.items():
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v
    return m
