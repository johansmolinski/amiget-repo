# SPDX-License-Identifier: GPL-3.0-or-later
"""Strict JSON loading (SPEC-001 §1) and canonical serialisation."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

__all__ = [
    "MAX_DEPTH",
    "MAX_MANIFEST_SIZE",
    "JsonError",
    "canonical_bytes",
    "load_strict",
    "loads_strict",
]

MAX_MANIFEST_SIZE = 1024 * 1024
MAX_DEPTH = 32


class JsonError(ValueError):
    pass


def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise JsonError(f"duplicate object key {k!r}")
        out[k] = v
    return out


def _reject_constant(name: str) -> Any:
    raise JsonError(f"invalid JSON constant {name}")


def _depth(obj: Any, limit: int) -> None:
    # iterative depth check: arrays and objects each count one level
    stack: list[tuple[Any, int]] = [(obj, 1)]
    while stack:
        o, d = stack.pop()
        if isinstance(o, dict | list):
            if d > limit:
                raise JsonError(f"nesting deeper than {limit} levels")
            children = o.values() if isinstance(o, dict) else o
            for c in children:
                if isinstance(c, dict | list):
                    stack.append((c, d + 1))


def loads_strict(
    data: bytes | str, max_size: int = MAX_MANIFEST_SIZE, max_depth: int = MAX_DEPTH
) -> Any:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_size:
        raise JsonError(f"document larger than {max_size} bytes")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise JsonError("UTF-8 byte order mark not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise JsonError(f"not valid UTF-8: {e}") from None
    try:
        obj = json.loads(text, object_pairs_hook=_pairs_hook, parse_constant=_reject_constant)
    except JsonError:
        raise
    except RecursionError:
        raise JsonError("nesting too deep") from None
    except json.JSONDecodeError as e:
        raise JsonError(f"invalid JSON: {e}") from None
    _depth(obj, max_depth)
    _check_numbers(obj)
    return obj


def _check_numbers(obj: Any) -> None:
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, float) and not math.isfinite(o):
            raise JsonError("non-finite number")
        if isinstance(o, str):
            _check_str(o)
        elif isinstance(o, dict):
            for k in o:
                _check_str(k)
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)


def _check_str(s: str) -> None:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise JsonError("string contains an unpaired surrogate") from None


def load_strict(path: Path) -> Any:
    size = path.stat().st_size
    if size > MAX_MANIFEST_SIZE:
        raise JsonError(f"{path}: document larger than {MAX_MANIFEST_SIZE} bytes")
    return loads_strict(path.read_bytes())


def canonical_bytes(obj: Any) -> bytes:
    """Canonical manifest JSON: sorted keys, compact separators, UTF-8, trailing LF."""
    text = json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return text.encode("utf-8") + b"\n"
