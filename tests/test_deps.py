# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from pathlib import Path

import pytest

from amiget_repo.deps import (
    DepError,
    format_dependency,
    match_constraint,
    parse_constraint,
    parse_dependency,
    parse_provide,
)

VECTORS = Path(__file__).resolve().parents[1] / "specs" / "vectors" / "deps.txt"


def _lines() -> list[tuple[str, str]]:
    out = []
    for raw in VECTORS.read_text(encoding="utf-8").split("\n"):
        if not raw or raw.startswith("#"):
            continue
        inp, expected = raw.rsplit("\t", 1)
        out.append((inp, expected))
    return out


@pytest.mark.parametrize("inp,expected", _lines())
def test_vector(inp: str, expected: str) -> None:
    if expected == "ERROR":
        with pytest.raises(DepError):
            format_dependency(inp)
    else:
        assert format_dependency(inp) == expected
        # canonical form is a fixed point
        assert format_dependency(expected) == expected


def test_vector_count() -> None:
    assert len(_lines()) == 35


def test_structure() -> None:
    d = parse_dependency("a | b >= 2 | c < 3, > 1")
    assert [a.target for a in d.alternatives] == ["a", "b", "c"]
    assert [str(c) for c in d.alternatives[2].constraints] == ["< 3", "> 1"]


def test_no_alternatives() -> None:
    with pytest.raises(DepError):
        parse_dependency("a | b", allow_alternatives=False)


def test_provide() -> None:
    p = parse_provide("api:bsdsocket = 4")
    assert p.target == "api:bsdsocket" and p.text == "4"
    assert str(parse_provide("amitcp")) == "amitcp"
    assert str(parse_provide("x=1.0_2")) == "x = 1.0_2"
    for bad in ["api:bsdsocket >= 4", "x ==1", "x = ", "X", "x = 1 2"]:
        with pytest.raises(DepError):
            parse_provide(bad)


@pytest.mark.parametrize(
    "cand,cons,ok",
    [
        ("1.0_1", ">= 1.0", True),
        ("1.0_7", ">= 1.0", True),
        ("1.0_2", "= 1.0_2", True),
        ("1.0_3", "= 1.0_2", False),
        ("1.0_9", "<= 1.0", True),
        ("1.1_1", "<= 1.0", False),
        ("1.0_1", "!= 1.0", False),
        ("2.04_1", "= 2.4", True),
        ("1.0-beta2_1", "< 1.0", True),
    ],
)
def test_match(cand: str, cons: str, ok: bool) -> None:
    assert match_constraint(cand, parse_constraint(cons)) is ok
