# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import pytest

from amiget_repo.conditions import (
    COMPAT_COMPLEX,
    COMPAT_RTG,
    ConditionError,
    SystemProfile,
    compat_summary,
    evaluate,
    validate_condition,
)

A1200 = SystemProfile(
    os_version="40.68",
    cpu="68020",
    cpu_features=frozenset({"isa020", "mul64", "movep"}),
    chipset="aga",
    rtg=False,
    chip_ram=2 * 1024 * 1024,
    fast_ram=0,
)


@pytest.mark.parametrize(
    "cond",
    [
        {"all": []},
        {"any": [{"os": ">= 37"}, {"cpu": ["68000"]}]},
        {"not": {"rtg": True}},
        {"os": ">=37"},
        {"os": "< 40.68"},
        {"cpu_feature": "fpu-6888x"},
        {"chipset": ["ocs", "ecs"]},
        {"chip_ram": ">= 524288"},
        {"fast_ram": "> 0"},
        {"platform": "amigaos"},
        {"option": "docs", "equals": True},
        {"variant": "020"},
        {"os": ">= 37", "x-note": "extension keys are ignored"},
    ],
)
def test_valid(cond: dict) -> None:
    validate_condition(cond)


@pytest.mark.parametrize(
    "cond",
    [
        {},
        {"os": ">= 37", "cpu": ["68000"]},
        {"os": "37"},
        {"os": ">= 3.1.4"},
        {"cpu": []},
        {"cpu": ["68000", "68000"]},
        {"cpu": ["80386"]},
        {"cpu_feature": "sse"},
        {"chipset": ["cd32"]},
        {"rtg": "yes"},
        {"chip_ram": "512k"},
        {"option": "docs"},
        {"option": "docs", "equals": [1]},
        {"platform": "linux"},
        {"frobnicate": 1},
        {"all": {"os": ">= 37"}},
        [],
    ],
)
def test_invalid(cond: object) -> None:
    with pytest.raises(ConditionError):
        validate_condition(cond)


def test_depth_limit() -> None:
    c: dict = {"os": ">= 37"}
    for _ in range(7):
        c = {"not": c}
    validate_condition(c)  # depth 8
    with pytest.raises(ConditionError):
        validate_condition({"not": c})


def test_references() -> None:
    opts = {
        "docs": {"type": "bool", "default": True},
        "lang": {"type": "enum", "values": ["en", "de"], "default": "en"},
    }
    validate_condition({"option": "lang", "equals": "de"}, opts)
    with pytest.raises(ConditionError):
        validate_condition({"option": "lang", "equals": "fr"}, opts)
    with pytest.raises(ConditionError):
        validate_condition({"option": "docs", "equals": "yes"}, opts)
    with pytest.raises(ConditionError):
        validate_condition({"option": "nope", "equals": 1}, opts)
    with pytest.raises(ConditionError):
        validate_condition({"variant": "060"}, opts, ["020", "000"])
    with pytest.raises(ConditionError):
        validate_condition({"variant": "020"}, allow_variant=False)


def test_evaluate() -> None:
    assert evaluate({"os": ">= 40"}, A1200) is True
    assert evaluate({"os": ">= 40.70"}, A1200) is False
    assert evaluate({"cpu_feature": "fpu"}, A1200) is False
    assert evaluate({"chipset": ["aga"]}, A1200) is True
    assert evaluate({"all": []}, A1200) is True
    assert evaluate({"any": []}, A1200) is False
    assert evaluate({"chip_ram": ">= 2097152"}, A1200) is True
    assert evaluate({"not": {"rtg": True}}, A1200) is True


def test_unknown_facts_three_valued() -> None:
    p = SystemProfile()
    assert evaluate({"cpu_feature": "isa020"}, p) is None
    assert evaluate({"not": {"cpu_feature": "isa020"}}, p) is None
    assert evaluate({"all": [{"cpu_feature": "isa020"}, {"platform": "amigaos"}]}, p) is None
    assert (
        evaluate({"all": [{"cpu_feature": "isa020"}, {"rtg": True}]}, SystemProfile(rtg=False))
        is False
    )
    assert evaluate({"any": [{"cpu_feature": "isa020"}, {"platform": "amigaos"}]}, p) is True


def test_options_and_variants() -> None:
    p = SystemProfile(options={"docs": True}, variant="020")
    assert evaluate({"option": "docs", "equals": True}, p) is True
    assert evaluate({"option": "docs", "equals": 1}, p) is False  # types must match
    assert evaluate({"variant": "000"}, p) is False


def test_summary_exact() -> None:
    s = compat_summary(
        {
            "all": [
                {"os": ">= 37"},
                {"os": ">= 39"},
                {"cpu_feature": "isa020"},
                {"chipset": ["ecs", "aga"]},
                {"chipset": ["aga"]},
                {"rtg": True},
                {"chip_ram": ">= 1048576"},
                {"fast_ram": ">= 2097152"},
                {"cpu": ["68030", "68040"]},
            ]
        }
    )
    assert (s.min_os, s.chipset_mask, s.compat_flags, s.cpu_features, s.cpu_models) == (
        39,
        4,
        COMPAT_RTG,
        1,
        0b11000,
    )
    assert (s.min_chip_kib, s.min_fast_kib) == (1024, 2048)
    assert compat_summary(None).compat_flags == 0
    assert compat_summary({"os": ">= 37"}).min_os == 37


@pytest.mark.parametrize(
    "cond",
    [
        {"any": [{"os": ">= 37"}]},
        {"os": "> 37"},
        {"rtg": False},
        {"os": ">= 40.68"},
        {"chip_ram": ">= 1000"},
        {"all": [{"chipset": ["ocs"]}, {"chipset": ["aga"]}]},
        {"platform": "amigaos"},
        {"all": [{"not": {"cpu": ["68000"]}}]},
    ],
)
def test_summary_complex(cond: dict) -> None:
    assert compat_summary(cond).compat_flags & COMPAT_COMPLEX


def test_summary_partial_encoding() -> None:
    s = compat_summary({"all": [{"os": ">= 39"}, {"any": [{"rtg": True}]}]})
    assert s.min_os == 39 and s.compat_flags & COMPAT_COMPLEX
