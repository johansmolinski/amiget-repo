# SPDX-License-Identifier: GPL-3.0-or-later
"""SPEC-001 §9.1 path grammar and §9.2 pattern subset."""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "ASSIGNS",
    "LOGICALS",
    "PathError",
    "Destination",
    "check_pattern",
    "check_source_path",
    "parse_destination",
    "pattern_match",
]

ASSIGNS = ("C", "LIBS", "DEVS", "L", "S", "ENVARC", "HELP", "FONTS", "LOCALE")
LOGICALS = ("APPDIR", "GAMESDIR", "DATADIR", "DOCDIR", "DEVDIR")
FIXED_VARIABLES = ("PKGNAME", "VERSION", "VARIANT")

_VAR_RE = re.compile(r"\$\{([^}]*)\}")
_OPTVAR_RE = re.compile(r"OPT:([a-z0-9_-]{1,32})\Z")
_PATTERN_FORBIDDEN = set("(|~[%')]")


class PathError(ValueError):
    pass


def _check_segment(seg: str, what: str) -> None:
    if seg == "":
        raise PathError(f"{what}: empty path segment")
    if seg in (".", ".."):
        raise PathError(f"{what}: segment {seg!r} not allowed")
    if "\x00" in seg or ":" in seg or "/" in seg:
        raise PathError(f"{what}: invalid character in segment {seg!r}")


def check_source_path(path: str) -> None:
    """``source-path = segment *( "/" segment )``."""
    if not isinstance(path, str) or path == "":
        raise PathError("source path must be a non-empty string")
    for seg in path.split("/"):
        _check_segment(seg, f"source path {path!r}")


@dataclass(frozen=True)
class Destination:
    root: str  # canonical root: "C:" (assign upper-cased) or "${DOCDIR}"
    segments: tuple[str, ...]
    trailing_slash: bool
    variables: tuple[str, ...]  # variable names used inside segments

    def key(self) -> str:
        """Case-insensitive comparison key (AmigaDOS names are case-insensitive)."""
        return self.root.upper() + "|" + "/".join(self.segments).upper()

    def child_key(self, name: str) -> str:
        return self.root.upper() + "|" + "/".join((*self.segments, name)).upper()

    def is_bare_root(self) -> bool:
        return not self.segments

    def text(self) -> str:
        if self.root.endswith(":"):
            return self.root + "/".join(self.segments)
        return self.root + ("/" + "/".join(self.segments) if self.segments else "")


def parse_destination(text: str, allow_trailing_slash: bool = False) -> Destination:
    if not isinstance(text, str) or not text:
        raise PathError("destination must be a non-empty string")
    if "\x00" in text:
        raise PathError(f"destination {text!r}: NUL byte")
    if text.startswith("/"):
        raise PathError(f"destination {text!r}: leading '/' (parent reference) not allowed")
    if text.startswith("${"):
        end = text.find("}")
        if end < 0:
            raise PathError(f"destination {text!r}: unterminated ${{")
        logical = text[2:end]
        if logical not in LOGICALS:
            raise PathError(f"destination {text!r}: unknown logical root {logical!r}")
        root = "${" + logical + "}"
        rest = text[end + 1 :]
        if rest.startswith("/"):
            rest = rest[1:]
    else:
        colon = text.find(":")
        if colon < 0:
            raise PathError(f"destination {text!r}: no assign or logical root")
        assign = text[:colon]
        if assign.upper() not in ASSIGNS:
            raise PathError(f"destination {text!r}: assign {assign!r} is not allowed")
        root = assign.upper() + ":"
        rest = text[colon + 1 :]
    trailing = False
    if rest.endswith("/"):
        if not allow_trailing_slash:
            raise PathError(f"destination {text!r}: trailing '/'")
        trailing = True
        rest = rest[:-1]
        if rest == "":
            raise PathError(f"destination {text!r}: '/' directly after the root")
    segments: tuple[str, ...] = tuple(rest.split("/")) if rest else ()
    variables: list[str] = []
    for seg in segments:
        # Variable references (including the ':' of ${OPT:name}) are recognised first;
        # the segment grammar applies to the text with references substituted.
        for m in _VAR_RE.finditer(seg):
            variables.append(m.group(1))
        literal = _VAR_RE.sub("V", seg)
        if "${" in literal:
            raise PathError(f"destination {text!r}: malformed variable in {seg!r}")
        _check_segment(literal if seg not in (".", "..") else seg, f"destination {text!r}")
    for var in variables:
        if var not in FIXED_VARIABLES and not _OPTVAR_RE.match(var):
            raise PathError(f"destination {text!r}: unknown variable ${{{var}}}")
    return Destination(root, segments, trailing, tuple(variables))


def check_pattern(pattern: str) -> None:
    """Allowed: literal characters, ``#?``, ``*`` and ``?`` (case-insensitive)."""
    if not isinstance(pattern, str) or pattern == "":
        raise PathError("pattern must be a non-empty string")
    if "/" in pattern or ":" in pattern or "\x00" in pattern:
        raise PathError(f"pattern {pattern!r}: '/' and ':' are not allowed")
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "#":
            if i + 1 >= len(pattern) or pattern[i + 1] != "?":
                raise PathError(f"pattern {pattern!r}: '#' must be followed by '?'")
            i += 2
            continue
        if ch in _PATTERN_FORBIDDEN:
            raise PathError(f"pattern {pattern!r}: metacharacter {ch!r} not supported")
        i += 1


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "#" and pattern[i + 1 : i + 2] == "?":
            out.append(".*")
            i += 2
            continue
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE | re.DOTALL)


def pattern_match(pattern: str, name: str) -> bool:
    check_pattern(pattern)
    return bool(_pattern_regex(pattern).match(name))
