# SPDX-License-Identifier: GPL-3.0-or-later
"""SPEC-001 §5 condition language and the SPEC-002 §6.7 compatibility summary."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .deps import DepError, parse_constraint
from .version import compare_upstream

__all__ = [
    "CPU_FEATURES",
    "CPU_MODELS",
    "CHIPSETS",
    "CompatSummary",
    "ConditionError",
    "SystemProfile",
    "canonical_condition",
    "compat_summary",
    "condition_mentions",
    "evaluate",
    "validate_condition",
]

MAX_CONDITION_DEPTH = 8
CPU_MODELS = ("68000", "68010", "68020", "68030", "68040", "68060")
CPU_FEATURES = ("isa020", "fpu", "fpu-6888x", "mmu", "mul64", "movep")
CHIPSETS = ("ocs", "ecs", "aga")
PREDICATES = (
    "all",
    "any",
    "not",
    "os",
    "cpu",
    "cpu_feature",
    "chipset",
    "rtg",
    "chip_ram",
    "fast_ram",
    "option",
    "variant",
    "platform",
)
_OS_VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+)?\Z")
_RAM_RE = re.compile(r"[ \t]*(>=|<=|!=|>|<|=)[ \t]*([0-9]{1,20})[ \t]*\Z")
_ID_RE = re.compile(r"[a-z0-9_-]{1,32}\Z")


class ConditionError(ValueError):
    pass


def canonical_condition(cond: Any) -> str:
    return json.dumps(cond, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _is_x_key(k: str) -> bool:
    return k.startswith("x-")


def _keys(cond: dict[str, Any]) -> list[str]:
    return [k for k in cond if not _is_x_key(k)]


def validate_condition(
    cond: Any,
    options: dict[str, Any] | None = None,
    variants: list[str] | None = None,
    allow_variant: bool = True,
    _depth: int = 1,
) -> None:
    """Validate a condition. ``options``/``variants`` (if given) are checked for references."""
    if _depth > MAX_CONDITION_DEPTH:
        raise ConditionError(f"condition nesting deeper than {MAX_CONDITION_DEPTH}")
    if not isinstance(cond, dict):
        raise ConditionError("condition must be an object")
    keys = _keys(cond)
    if "option" in keys:
        if sorted(keys) != ["equals", "option"]:
            raise ConditionError("'option' predicate needs exactly 'option' and 'equals'")
        name = cond["option"]
        val = cond["equals"]
        if not isinstance(name, str) or not _ID_RE.match(name):
            raise ConditionError(f"invalid option name {name!r}")
        if isinstance(val, dict | list):
            raise ConditionError("'equals' must be a JSON scalar")
        if options is not None:
            if name not in options:
                raise ConditionError(f"condition references unknown option {name!r}")
            _check_option_value(name, options[name], val)
        return
    if len(keys) != 1:
        raise ConditionError(f"condition must have exactly one predicate key, got {keys}")
    key = keys[0]
    val = cond[key]
    if key not in PREDICATES:
        raise ConditionError(f"unknown condition predicate {key!r}")
    if key in ("all", "any"):
        if not isinstance(val, list):
            raise ConditionError(f"'{key}' takes an array")
        for c in val:
            validate_condition(c, options, variants, allow_variant, _depth + 1)
    elif key == "not":
        validate_condition(val, options, variants, allow_variant, _depth + 1)
    elif key == "os":
        if not isinstance(val, str):
            raise ConditionError("'os' takes a string '<op> <version>'")
        try:
            c = parse_constraint(val)
        except DepError as e:
            raise ConditionError(f"invalid os constraint {val!r}: {e}") from None
        if not _OS_VERSION_RE.match(c.text):
            raise ConditionError(f"os version must be 'version[.revision]': {val!r}")
    elif key == "cpu":
        if not isinstance(val, list) or not val:
            raise ConditionError("'cpu' takes a non-empty array of CPU models")
        if len(set(map(str, val))) != len(val):
            raise ConditionError("duplicate CPU model")
        for m in val:
            if m not in CPU_MODELS:
                raise ConditionError(f"unknown CPU model {m!r}")
    elif key == "cpu_feature":
        if val not in CPU_FEATURES:
            raise ConditionError(f"unknown CPU feature {val!r}")
    elif key == "chipset":
        if not isinstance(val, list) or not val:
            raise ConditionError("'chipset' takes a non-empty array")
        if len(set(map(str, val))) != len(val):
            raise ConditionError("duplicate chipset")
        for m in val:
            if m not in CHIPSETS:
                raise ConditionError(f"unknown chipset {m!r}")
    elif key == "rtg":
        if not isinstance(val, bool):
            raise ConditionError("'rtg' takes true or false")
    elif key in ("chip_ram", "fast_ram"):
        if not isinstance(val, str) or not _RAM_RE.match(val):
            raise ConditionError(f"'{key}' takes '<op> <bytes>', got {val!r}")
    elif key == "variant":
        if not allow_variant:
            raise ConditionError("'variant' predicate is not allowed in variant conditions")
        if not isinstance(val, str) or not _ID_RE.match(val):
            raise ConditionError(f"invalid variant id {val!r}")
        if variants is not None and val not in variants:
            raise ConditionError(f"condition references unknown variant {val!r}")
    elif key == "platform":
        if val != "amigaos":
            raise ConditionError(f"unknown platform {val!r}")


def _check_option_value(name: str, opt: Any, val: Any) -> None:
    if not isinstance(opt, dict):
        return
    t = opt.get("type")
    if t == "bool" and not isinstance(val, bool):
        raise ConditionError(f"option {name!r} is bool; 'equals' must be true/false")
    if t == "enum" and val not in (opt.get("values") or []):
        raise ConditionError(f"option {name!r}: {val!r} is not one of its values")
    if t == "string" and not isinstance(val, str):
        raise ConditionError(f"option {name!r} is a string option")


def condition_mentions(cond: Any, predicate: str) -> bool:
    stack = [cond]
    while stack:
        c = stack.pop()
        if isinstance(c, dict):
            if predicate in c:
                return True
            for k in ("all", "any"):
                if isinstance(c.get(k), list):
                    stack.extend(c[k])
            if "not" in c:
                stack.append(c["not"])
    return False


# --- evaluation -----------------------------------------------------------------


@dataclass
class SystemProfile:
    """Detected system facts; ``None`` means unknown."""

    os_version: str | None = None  # exec "version.revision", e.g. "40.68"
    cpu: str | None = None
    cpu_features: frozenset[str] | None = None
    chipset: str | None = None
    rtg: bool | None = None
    chip_ram: int | None = None  # bytes
    fast_ram: int | None = None  # bytes
    platform: str = "amigaos"
    options: dict[str, Any] = field(default_factory=dict)
    variant: str | None = None


def _cmp(op: str, r: int) -> bool:
    return {"=": r == 0, "!=": r != 0, "<": r < 0, "<=": r <= 0, ">": r > 0, ">=": r >= 0}[op]


def evaluate(cond: Any, profile: SystemProfile) -> bool | None:
    """Kleene three-valued evaluation; ``None`` means unknown."""
    keys = _keys(cond)
    if "option" in keys:
        if cond["option"] not in profile.options:
            return None
        v = profile.options[cond["option"]]
        e = cond["equals"]
        return type(v) is type(e) and v == e
    key = keys[0]
    val = cond[key]
    if key == "all":
        results = [evaluate(c, profile) for c in val]
        if any(r is False for r in results):
            return False
        return None if any(r is None for r in results) else True
    if key == "any":
        results = [evaluate(c, profile) for c in val]
        if any(r is True for r in results):
            return True
        return None if any(r is None for r in results) else False
    if key == "not":
        r = evaluate(val, profile)
        return None if r is None else not r
    if key == "os":
        if profile.os_version is None:
            return None
        c = parse_constraint(val)
        return _cmp(c.op, compare_upstream(profile.os_version, c.text))
    if key == "cpu":
        return None if profile.cpu is None else profile.cpu in val
    if key == "cpu_feature":
        return None if profile.cpu_features is None else val in profile.cpu_features
    if key == "chipset":
        return None if profile.chipset is None else profile.chipset in val
    if key == "rtg":
        return None if profile.rtg is None else profile.rtg == val
    if key in ("chip_ram", "fast_ram"):
        have = profile.chip_ram if key == "chip_ram" else profile.fast_ram
        if have is None:
            return None
        m = _RAM_RE.match(val)
        assert m
        want = int(m.group(2))
        return _cmp(m.group(1), (have > want) - (have < want))
    if key == "variant":
        return None if profile.variant is None else bool(profile.variant == val)
    if key == "platform":
        return bool(profile.platform == val)
    raise ConditionError(f"unknown predicate {key!r}")


# --- compatibility summary (SPEC-002 §6.7) ----------------------------------------

CHIPSET_BITS = {"ocs": 1, "ecs": 2, "aga": 4}
CPU_FEATURE_BITS = {f: 1 << i for i, f in enumerate(CPU_FEATURES)}
CPU_MODEL_BITS = {m: 1 << i for i, m in enumerate(CPU_MODELS)}
COMPAT_COMPLEX = 1
COMPAT_RTG = 2


@dataclass
class CompatSummary:
    min_os: int = 0
    chipset_mask: int = 0
    compat_flags: int = 0
    cpu_features: int = 0
    cpu_models: int = 0
    min_chip_kib: int = 0
    min_fast_kib: int = 0


def compat_summary(requires: Any) -> CompatSummary:
    """Derive the VERS compatibility summary from a top-level ``requires`` condition.

    Exact for a single predicate or an ``all`` of predicates of the encodable kinds
    (``os >=``, ``cpu``, ``cpu_feature``, ``chipset``, ``rtg: true``, ``chip_ram >=``,
    ``fast_ram >=``); otherwise ``complex`` is set and encodable top-level conjuncts
    are still encoded.
    """
    s = CompatSummary()
    if requires is None:
        return s
    keys = _keys(requires)
    conjuncts = requires["all"] if keys == ["all"] else [requires]
    complex_ = False
    chip_set: int | None = None
    model_set: int | None = None
    for c in conjuncts:
        ck = _keys(c)
        k = ck[0] if len(ck) == 1 else "option"
        v = c.get(k)
        if k == "os":
            con = parse_constraint(v)
            if con.op == ">=":
                major, _, minor = con.text.partition(".")
                n = int(major)
                if n > 0xFFFF:
                    complex_ = True
                    continue
                s.min_os = max(s.min_os, n)
                if minor and int(minor) != 0:
                    complex_ = True  # revision not representable
            else:
                complex_ = True
        elif k == "cpu":
            mask = 0
            for m in v:
                mask |= CPU_MODEL_BITS[m]
            model_set = mask if model_set is None else model_set & mask
        elif k == "cpu_feature":
            s.cpu_features |= CPU_FEATURE_BITS[v]
        elif k == "chipset":
            mask = 0
            for m in v:
                mask |= CHIPSET_BITS[m]
            chip_set = mask if chip_set is None else chip_set & mask
        elif k == "rtg":
            if v is True:
                s.compat_flags |= COMPAT_RTG
            else:
                complex_ = True
        elif k in ("chip_ram", "fast_ram"):
            m = _RAM_RE.match(v)
            assert m
            if m.group(1) != ">=":
                complex_ = True
                continue
            b = int(m.group(2))
            kib = -(-b // 1024)
            if b % 1024 or kib > 0xFFFFFFFF:
                complex_ = True
                kib = min(kib, 0xFFFFFFFF)
            if k == "chip_ram":
                s.min_chip_kib = max(s.min_chip_kib, kib)
            else:
                s.min_fast_kib = max(s.min_fast_kib, kib)
        else:
            complex_ = True
    if model_set is not None:
        if model_set == 0:
            complex_ = True  # impossible conjunction; 0 would mean "unrestricted"
        s.cpu_models = model_set
    if chip_set is not None:
        if chip_set == 0:
            complex_ = True
        s.chipset_mask = chip_set
    if complex_:
        s.compat_flags |= COMPAT_COMPLEX
    return s
