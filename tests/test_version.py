# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from pathlib import Path

import pytest

from amiget_repo.version import VersionError, compare_versions, parse_version

VECTORS = Path(__file__).resolve().parents[1] / "specs" / "vectors" / "versions.txt"


def _lines() -> list[tuple[str, str, str]]:
    out = []
    for raw in VECTORS.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        a, op, b = raw.split()
        out.append((a, op, b))
    return out


SIGN = {"<": -1, "=": 0, ">": 1}


@pytest.mark.parametrize("a,op,b", _lines())
def test_vector(a: str, op: str, b: str) -> None:
    assert compare_versions(a, b) == SIGN[op]
    assert compare_versions(b, a) == -SIGN[op]


def test_vector_count() -> None:
    assert len(_lines()) >= 50


@pytest.mark.parametrize(
    "bad",
    ["", "_1", "1.0_", "1.0_a", ":1.0", "a:1.0", "1.0 beta", ".1", "-1", "1:2:3", "1.0_1_2", "ä"],
)
def test_invalid(bad: str) -> None:
    with pytest.raises(VersionError):
        parse_version(bad)


def test_parse_fields() -> None:
    v = parse_version("1:3.9_2")
    assert (v.epoch, v.upstream, v.revision) == (1, "3.9", 2)
    assert v.text() == "1:3.9_2"
    assert v.release_text() == "1:3.9_2"
    assert parse_version("0:1.0_1").release_text() == "1.0_1"
    assert parse_version("1.0").revision is None
