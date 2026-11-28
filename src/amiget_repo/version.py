# SPDX-License-Identifier: GPL-3.0-or-later
"""SPEC-001 §3 versions: parsing and comparison.

A *full version* is ``[epoch ":"] upstream ["_" revision]``.  Upstream strings
are compared part by part with the kind ordering ``PRE < END < ALPHA < NUM``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

__all__ = [
    "Version",
    "VersionError",
    "compare_upstream",
    "compare_versions",
    "parse_version",
    "is_valid_upstream",
]

PRERELEASE_WORDS: dict[str, int] = {"dev": 1, "alpha": 2, "beta": 3, "pre": 4, "rc": 5}

_UPSTREAM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+~-]*\Z")
_DIGITS_RE = re.compile(r"[0-9]+\Z")

# Part kinds, ordered PRE < END < ALPHA < NUM.
_PRE, _END, _ALPHA, _NUM = 0, 1, 2, 3


class VersionError(ValueError):
    """Raised for syntactically invalid versions."""


def is_valid_upstream(text: str) -> bool:
    return bool(_UPSTREAM_RE.match(text)) and text.isascii()


Part = tuple[int, int | str]


def _parts(upstream: str) -> list[Part]:
    parts: list[Part] = []
    i, n = 0, len(upstream)
    while i < n:
        ch = upstream[i]
        if ch.isdigit():
            j = i
            while j < n and upstream[j].isdigit():
                j += 1
            digits = upstream[i:j].lstrip("0")
            parts.append((_NUM, digits))
            i = j
        elif ch.isalpha():
            j = i
            while j < n and upstream[j].isalpha():
                j += 1
            word = upstream[i:j].lower()
            if word in PRERELEASE_WORDS:
                parts.append((_PRE, PRERELEASE_WORDS[word]))
            else:
                parts.append((_ALPHA, word))
            i = j
        elif ch == "~":
            parts.append((_PRE, 0))
            i += 1
        else:  # separators . - +
            i += 1
    return parts


def _cmp_num(a: str, b: str) -> int:
    # Leading zeros already stripped: compare by length, then lexically.
    if len(a) != len(b):
        return -1 if len(a) < len(b) else 1
    if a == b:
        return 0
    return -1 if a < b else 1


def compare_upstream(a: str, b: str) -> int:
    """Compare two upstream version strings; returns -1, 0 or 1."""
    pa, pb = _parts(a), _parts(b)
    for i in range(max(len(pa), len(pb))):
        ka, va = pa[i] if i < len(pa) else (_END, "")
        kb, vb = pb[i] if i < len(pb) else (_END, "")
        if ka != kb:
            return -1 if ka < kb else 1
        if ka == _END:
            return 0
        if ka == _NUM:
            assert isinstance(va, str) and isinstance(vb, str)
            c = _cmp_num(va, vb)
        elif ka == _PRE:
            assert isinstance(va, int) and isinstance(vb, int)
            c = (va > vb) - (va < vb)
        else:
            assert isinstance(va, str) and isinstance(vb, str)
            c = (va > vb) - (va < vb)
        if c:
            return c
    return 0


@total_ordering
@dataclass(frozen=True)
class Version:
    """A parsed full version. ``revision`` is ``None`` when not specified."""

    epoch: int
    upstream: str
    revision: int | None
    epoch_given: bool = False

    def __str__(self) -> str:
        return self.text()

    def text(self) -> str:
        s = self.upstream
        if self.epoch_given or self.epoch:
            s = f"{self.epoch}:{s}"
        if self.revision is not None:
            s = f"{s}_{self.revision}"
        return s

    def release_text(self) -> str:
        """``[epoch:]upstream_revision`` with the epoch omitted when 0 (AGIX dump form)."""
        s = self.upstream if self.epoch == 0 else f"{self.epoch}:{self.upstream}"
        return f"{s}_{self.revision if self.revision is not None else 0}"

    def compare(self, other: Version) -> int:
        return compare_versions(self, other)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return compare_versions(self, other) == 0

    def __lt__(self, other: Version) -> bool:
        return compare_versions(self, other) < 0

    def __hash__(self) -> int:  # pragma: no cover - equality is not hash-consistent by design
        raise TypeError("Version objects are not hashable (2.4 == 2.04)")


def parse_version(text: str) -> Version:
    """Parse ``[epoch:]upstream[_revision]``; raises :class:`VersionError`."""
    if not isinstance(text, str) or not text or not text.isascii():
        raise VersionError(f"invalid version {text!r}")
    epoch = 0
    epoch_given = False
    rest = text
    if ":" in rest:
        e, rest = rest.split(":", 1)
        if not _DIGITS_RE.match(e):
            raise VersionError(f"invalid epoch in {text!r}")
        epoch = int(e)
        epoch_given = True
    revision: int | None = None
    if "_" in rest:
        rest, r = rest.split("_", 1)
        if not _DIGITS_RE.match(r):
            raise VersionError(f"invalid revision in {text!r}")
        revision = int(r)
    if not is_valid_upstream(rest):
        raise VersionError(f"invalid upstream version in {text!r}")
    return Version(epoch, rest, revision, epoch_given)


def compare_versions(a: Version | str, b: Version | str) -> int:
    """Compare full versions per SPEC-001 §3.2 (revision only when both sides have one)."""
    va = parse_version(a) if isinstance(a, str) else a
    vb = parse_version(b) if isinstance(b, str) else b
    if va.epoch != vb.epoch:
        return -1 if va.epoch < vb.epoch else 1
    c = compare_upstream(va.upstream, vb.upstream)
    if c:
        return c
    if va.revision is not None and vb.revision is not None and va.revision != vb.revision:
        return -1 if va.revision < vb.revision else 1
    return 0


def release_key(epoch: int, upstream: str, revision: int) -> Version:
    return Version(epoch, upstream, revision)
