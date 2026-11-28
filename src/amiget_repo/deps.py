# SPDX-License-Identifier: GPL-3.0-or-later
"""SPEC-001 §4.2 dependency and provide strings."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .version import Version, VersionError, compare_versions, parse_version

__all__ = [
    "OPS",
    "Alternative",
    "Constraint",
    "DepError",
    "Dependency",
    "Provide",
    "format_dependency",
    "is_package_id",
    "match_constraint",
    "parse_constraint",
    "parse_dependency",
    "parse_provide",
    "split_id",
]

OPS = (">=", "<=", "!=", ">", "<", "=")
NAMESPACES = ("game", "api")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9.+-]{0,63}\Z")
_TARGET_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789.+-:")
_VERSION_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.+-~_:")
_WSP = " \t"


class DepError(ValueError):
    """Invalid dependency/provide string."""


def is_package_id(text: str) -> bool:
    """SPEC-001 §2.1 package-id (namespaces game:, api:)."""
    if not isinstance(text, str) or not text.isascii():
        return False
    if ":" in text:
        ns, name = text.split(":", 1)
        if ns not in NAMESPACES:
            return False
    else:
        name = text
    return bool(_NAME_RE.match(name))


def split_id(pkg_id: str) -> tuple[str | None, str]:
    if ":" in pkg_id:
        ns, name = pkg_id.split(":", 1)
        return ns, name
    return None, pkg_id


@dataclass(frozen=True)
class Constraint:
    op: str
    version: Version
    text: str  # version text as written

    def __str__(self) -> str:
        return f"{self.op} {self.text}"


@dataclass(frozen=True)
class Alternative:
    target: str
    constraints: tuple[Constraint, ...]

    def __str__(self) -> str:
        if not self.constraints:
            return self.target
        return self.target + " " + ", ".join(str(c) for c in self.constraints)


@dataclass(frozen=True)
class Dependency:
    alternatives: tuple[Alternative, ...]

    def __str__(self) -> str:
        return " | ".join(str(a) for a in self.alternatives)


@dataclass(frozen=True)
class Provide:
    target: str
    version: Version | None
    text: str | None

    def __str__(self) -> str:
        return self.target if self.text is None else f"{self.target} = {self.text}"


class _Scanner:
    def __init__(self, s: str) -> None:
        self.s = s
        self.i = 0

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in _WSP:
            self.i += 1

    def eof(self) -> bool:
        return self.i >= len(self.s)

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def take_while(self, chars: set[str]) -> str:
        j = self.i
        while j < len(self.s) and self.s[j] in chars:
            j += 1
        tok = self.s[self.i : j]
        self.i = j
        return tok

    def op(self) -> str | None:
        for op in OPS:
            if self.s.startswith(op, self.i):
                self.i += len(op)
                return op
        return None


def _target(sc: _Scanner) -> str:
    tok = sc.take_while(_TARGET_CHARS)
    if not tok:
        raise DepError(f"expected package or capability at offset {sc.i} in {sc.s!r}")
    if not is_package_id(tok):
        raise DepError(f"invalid target {tok!r}")
    return tok


def _version(sc: _Scanner) -> tuple[Version, str]:
    tok = sc.take_while(_VERSION_CHARS)
    if not tok:
        raise DepError(f"expected version at offset {sc.i} in {sc.s!r}")
    try:
        return parse_version(tok), tok
    except VersionError as e:
        raise DepError(str(e)) from None


def _constraint(sc: _Scanner) -> Constraint:
    op = sc.op()
    if op is None:
        raise DepError(f"expected operator at offset {sc.i} in {sc.s!r}")
    sc.ws()
    v, text = _version(sc)
    return Constraint(op, v, text)


def _check_type(s: object) -> str:
    if not isinstance(s, str):
        raise DepError("dependency must be a string")
    if not s.isascii():
        raise DepError("dependency strings are ASCII")
    return s


def parse_dependency(s: str, allow_alternatives: bool = True) -> Dependency:
    s = _check_type(s)
    sc = _Scanner(s)
    alts: list[Alternative] = []
    while True:
        sc.ws()
        target = _target(sc)
        sc.ws()
        cons: list[Constraint] = []
        if sc.peek() and sc.peek() in "<>=!":
            cons.append(_constraint(sc))
            sc.ws()
            while sc.peek() == ",":
                sc.i += 1
                sc.ws()
                cons.append(_constraint(sc))
                sc.ws()
        alts.append(Alternative(target, tuple(cons)))
        if sc.eof():
            break
        if sc.peek() != "|":
            raise DepError(f"unexpected {sc.peek()!r} at offset {sc.i} in {s!r}")
        sc.i += 1
    if not allow_alternatives and len(alts) > 1:
        raise DepError(f"alternatives are not allowed here: {s!r}")
    return Dependency(tuple(alts))


def parse_constraint(s: str) -> Constraint:
    """Parse a bare constraint such as ``>= 4.0`` (probe versions, ``os``)."""
    s = _check_type(s)
    sc = _Scanner(s)
    sc.ws()
    c = _constraint(sc)
    sc.ws()
    if not sc.eof():
        raise DepError(f"trailing characters in constraint {s!r}")
    return c


def parse_provide(s: str) -> Provide:
    s = _check_type(s)
    sc = _Scanner(s)
    sc.ws()
    target = _target(sc)
    sc.ws()
    version: Version | None = None
    text: str | None = None
    if not sc.eof():
        if sc.peek() != "=" or sc.s.startswith("==", sc.i):
            raise DepError(f"provide must be 'target [= version]': {s!r}")
        sc.i += 1
        sc.ws()
        version, text = _version(sc)
        sc.ws()
        if not sc.eof():
            raise DepError(f"trailing characters in provide {s!r}")
    return Provide(target, version, text)


def format_dependency(s: str) -> str:
    """Canonical form: alternatives joined by ' | ', constraints by ', '."""
    return str(parse_dependency(s))


def match_constraint(candidate: Version | str, c: Constraint) -> bool:
    """SPEC-001 §4.3: the revision participates only if the constraint has one."""
    cand = parse_version(candidate) if isinstance(candidate, str) else candidate
    if c.version.revision is None:
        cand = Version(cand.epoch, cand.upstream, None)
    r = compare_versions(cand, c.version)
    return {
        "=": r == 0,
        "!=": r != 0,
        "<": r < 0,
        "<=": r <= 0,
        ">": r > 0,
        ">=": r >= 0,
    }[c.op]
