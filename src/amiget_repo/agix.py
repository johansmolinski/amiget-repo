# SPDX-License-Identifier: GPL-3.0-or-later
"""AGIX binary catalogue, format 1.0 (SPEC-002 §6): writer, reader, validator, dump.

The writer and the reader are deliberately separate code paths: the reader decodes
every field explicitly from bytes (never from writer-side objects) so that tests
exercise a real round trip.
"""

from __future__ import annotations

import functools
import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .conditions import (
    CHIPSET_BITS,
    CPU_FEATURE_BITS,
    compat_summary,
)
from .deps import parse_dependency, parse_provide
from .manifest import DEP_FIELDS, Manifest
from .version import Version, compare_versions

__all__ = [
    "AgixError",
    "AgixIndex",
    "AgixRelease",
    "ValidationError",
    "dump",
    "read_agix",
    "validate_agix",
    "write_agix",
]

MAGIC = b"AGIX"
MAJOR, MINOR = 1, 0
HEADER_SIZE = 32
DIR_ENTRY = 20
NONE = 0xFFFFFFFF
MAX_SECTIONS = 4096

REC_META, REC_PKGS, REC_VERS, REC_DEPS, REC_PROV, REC_VIDX, REC_GAME = 8, 32, 96, 16, 12, 8, 64
SECTION_ORDER = ("META", "STRS", "PKGS", "VERS", "DEPS", "PROV", "VIDX", "CATL", "GAME", "SRCH")
REQUIRED = ("META", "STRS", "PKGS", "VERS", "DEPS")
RECORD_SIZES = {
    "META": REC_META,
    "PKGS": REC_PKGS,
    "VERS": REC_VERS,
    "DEPS": REC_DEPS,
    "PROV": REC_PROV,
    "VIDX": REC_VIDX,
    "GAME": REC_GAME,
}
KINDS = ("software", "game", "meta", "external")
DEP_KINDS = DEP_FIELDS  # depends recommends suggests conflicts replaces
OPS = ("-", "=", "!=", "<", "<=", ">", ">=")
GAME_CHIPSET_BITS = {**CHIPSET_BITS, "cd32": 8}
CONTROL_BITS = {"joystick": 1, "mouse": 2, "keyboard": 4, "cd32pad": 8, "lightgun": 16}
VERS_FLAG_VARIANTS = 1
VERS_FLAG_USER_SOURCES = 2
GAME_FLAG_USER_DATA = 1
GAME_FLAG_FREE_DATA = 2


class AgixError(ValueError):
    pass


# =============================================================================
# Writer
# =============================================================================


@dataclass
class AgixRelease:
    """One release as seen by the index writer."""

    manifest: Manifest
    manifest_path: str  # relative to the repository base
    manifest_size: int
    manifest_sha256: bytes


class _Strings:
    def __init__(self) -> None:
        self.values: set[bytes] = set()
        self.offsets: dict[bytes, int] = {}

    def add(self, s: str | None) -> None:
        if s is None:
            return
        b = s.encode("utf-8")
        if len(b) > 0xFFFF:
            raise AgixError(f"string longer than 65535 bytes: {s[:40]!r}…")
        self.values.add(b)

    def build(self) -> bytes:
        out = bytearray(b"\x00\x00")
        self.offsets = {b"": 0}
        for b in sorted(self.values - {b""}):
            self.offsets[b] = len(out)
            out += struct.pack(">H", len(b)) + b
        if len(out) > 0xFFFFFFFE:
            raise AgixError("string table too large")
        return bytes(out)

    def ref(self, s: str | None) -> int:
        if s is None:
            return NONE
        return self.offsets[s.encode("utf-8")]


def _join(values: Iterable[str] | None, sep: str = "\n") -> str | None:
    if values is None:
        return None
    vals = list(values)
    if not vals:
        return None
    return sep.join(vals)


@dataclass
class _GameRec:
    title: str | None
    alt: str | None
    developer: str | None
    publisher: str | None
    genres: str | None
    languages: str | None
    extra: str | None
    year: int
    players: int
    chipset: int
    controls: int
    flags: int
    whdload_min: int
    chip_kib: int
    fast_kib: int
    cpu: int
    pkg: int


def _game_record(game: dict[str, Any], pkg_index: int) -> _GameRec:
    def s(key: str) -> str | None:
        v = game.get(key)
        return v if isinstance(v, str) else None

    hw = game.get("hardware") or {}
    wh = game.get("whdload") or {}
    chip = 0
    for c in game.get("chipset") or []:
        chip |= GAME_CHIPSET_BITS[c]
    ctl = 0
    for c in game.get("controls") or []:
        ctl |= CONTROL_BITS[c]
    cpu = 0
    for f in hw.get("cpu_features") or []:
        cpu |= CPU_FEATURE_BITS[f]
    flags = 0
    if game.get("data") == "user":
        flags |= GAME_FLAG_USER_DATA
    if game.get("data") == "free":
        flags |= GAME_FLAG_FREE_DATA
    ids = game.get("ids") or {}
    extra = _join(f"{k}={ids[k]}" for k in sorted(ids)) if ids else None
    players = (game.get("players") or {}).get("max", 0)
    if not 0 <= players <= 255:
        raise AgixError("players.max out of range")
    year = game.get("year", 0)
    if not 0 <= year <= 0xFFFF:
        raise AgixError("year out of range")
    return _GameRec(
        title=s("title"),
        alt=_join(game.get("alt_titles")),
        developer=s("developer"),
        publisher=s("publisher"),
        genres=_join(game.get("genres")),
        languages=_join(game.get("languages")),
        extra=extra,
        year=year,
        players=players,
        chipset=chip,
        controls=ctl,
        flags=flags,
        whdload_min=int(wh.get("min_version", 0)),
        chip_kib=int(hw.get("chip_ram_kib", 0)),
        fast_kib=int(hw.get("fast_ram_kib", 0)),
        cpu=cpu,
        pkg=pkg_index,
    )


def _search_text(m: dict[str, Any]) -> bytes:
    parts: list[str] = [m["id"], m["name"], m["summary"], *m.get("categories", [])]
    game = m.get("game")
    if isinstance(game, dict):
        parts.append(game["title"])
        parts.extend(game.get("alt_titles") or [])
        parts.extend(game.get("genres") or [])
        for k in ("developer", "publisher"):
            if isinstance(game.get(k), str):
                parts.append(game[k])
    raw = "\n".join(p for p in parts if p).encode("utf-8")
    folded = bytes(b + 32 if 0x41 <= b <= 0x5A else b for b in raw)
    if len(folded) > 0xFFFF:
        raise AgixError(f"search text of {m['id']} longer than 65535 bytes")
    return folded


def _align4(n: int) -> int:
    return (n + 3) & ~3


def write_agix(releases: Sequence[AgixRelease], meta: dict[str, str]) -> bytes:
    """Build an AGIX 1.0 file. Output is a pure function of the inputs (§6.10)."""
    for k in ("repository", "sequence", "generator"):
        if k not in meta:
            raise AgixError(f"META key {k!r} is required")

    by_pkg: dict[str, list[AgixRelease]] = {}
    for r in releases:
        by_pkg.setdefault(r.manifest.id, []).append(r)
    pkg_ids = sorted(by_pkg, key=lambda s: s.encode("utf-8"))
    for pid in pkg_ids:
        vs = by_pkg[pid]
        vs.sort(key=_newest_first_key)
        for a, b in zip(vs, vs[1:], strict=False):
            if compare_versions(a.manifest.version, b.manifest.version) == 0:
                raise AgixError(
                    f"{pid}: versions {a.manifest.version} and {b.manifest.version} compare equal"
                )

    strings = _Strings()
    for k, v in meta.items():
        strings.add(k)
        strings.add(v)

    # Collect per-version derived data.
    pkg_rows: list[dict[str, Any]] = []
    vers_rows: list[dict[str, Any]] = []
    deps_rows: list[tuple[int, int, int, int, str, str | None]] = []
    prov_rows: list[tuple[int, str, str | None]] = []
    games: list[_GameRec] = []
    categories: set[str] = set()

    for pi, pid in enumerate(pkg_ids):
        vs = by_pkg[pid]
        newest = vs[0].manifest.data
        cats = list(newest.get("categories") or [])
        categories.update(cats)
        game_index = NONE
        game_obj = newest.get("game")
        if isinstance(game_obj, dict):
            game_index = len(games)
            games.append(_game_record(game_obj, pi))
        pkg_rows.append(
            {
                "id": pid,
                "name": newest["name"],
                "summary": newest["summary"],
                "first": len(vers_rows),
                "count": len(vs),
                "kind": KINDS.index(newest.get("kind", "software")),
                "cats": cats,
                "game": game_index,
            }
        )
        strings.add(pid)
        strings.add(newest["name"])
        strings.add(newest["summary"])
        for r in vs:
            m = r.manifest.data
            vi = len(vers_rows)
            first_dep = len(deps_rows)
            for kind_i, fld in enumerate(DEP_KINDS):
                for clause_i, dep_s in enumerate(m.get(fld) or []):
                    dep = parse_dependency(dep_s)
                    for alt_i, alt in enumerate(dep.alternatives):
                        if clause_i > 0xFFFF or alt_i > 0xFFFF:
                            raise AgixError("too many dependency clauses")
                        strings.add(alt.target)
                        if not alt.constraints:
                            deps_rows.append((kind_i, 0, clause_i, alt_i, alt.target, None))
                        for c in alt.constraints:
                            strings.add(c.text)
                            deps_rows.append(
                                (kind_i, OPS.index(c.op), clause_i, alt_i, alt.target, c.text)
                            )
            first_prov = len(prov_rows)
            for p_s in m.get("provides") or []:
                p = parse_provide(p_s)
                strings.add(p.target)
                strings.add(p.text)
                prov_rows.append((vi, p.target, p.text))
            summ = compat_summary(m.get("requires"))
            flags = 0
            if m.get("variants"):
                flags |= VERS_FLAG_VARIANTS
            if any(s.get("kind") == "user" for s in m.get("sources") or []):
                flags |= VERS_FLAG_USER_SOURCES
            strings.add(r.manifest.upstream)
            strings.add(r.manifest_path)
            if len(r.manifest_sha256) != 32:
                raise AgixError("manifest digest must be 32 bytes")
            vers_rows.append(
                {
                    "pkg": pi,
                    "upstream": r.manifest.upstream,
                    "epoch": r.manifest.epoch,
                    "revision": r.manifest.revision,
                    "path": r.manifest_path,
                    "size": r.manifest_size,
                    "sha": r.manifest_sha256,
                    "first_dep": first_dep,
                    "dep_count": len(deps_rows) - first_dep,
                    "first_prov": first_prov,
                    "prov_count": len(prov_rows) - first_prov,
                    "summary": summ,
                    "flags": flags,
                }
            )
    cat_list = sorted(categories, key=lambda s: s.encode("utf-8"))
    for c in cat_list:
        strings.add(c)
    for g in games:
        for s in (g.title, g.alt, g.developer, g.publisher, g.genres, g.languages, g.extra):
            strings.add(s)

    strs = strings.build()
    sref = strings.ref

    # META
    meta_b = bytearray()
    for k in sorted(meta, key=lambda s: s.encode("utf-8")):
        meta_b += struct.pack(">II", sref(k), sref(meta[k]))

    # CATL
    catl_b = bytearray()
    cat_offsets: list[int] = []
    if cat_list:
        if len(cat_list) > 0xFFFF:
            raise AgixError("too many categories")
        cat_num = {c: i for i, c in enumerate(cat_list)}
        catl_b += struct.pack(">H", len(cat_list))
        for c in cat_list:
            catl_b += struct.pack(">I", sref(c))
        for row in pkg_rows:
            if row["cats"]:
                cat_offsets.append(len(catl_b))
                catl_b += struct.pack(">H", len(row["cats"]))
                for c in row["cats"]:
                    catl_b += struct.pack(">H", cat_num[c])
            else:
                cat_offsets.append(NONE)
    else:
        cat_offsets = [NONE] * len(pkg_rows)

    # PKGS
    pkgs_b = bytearray()
    for row, cat_off in zip(pkg_rows, cat_offsets, strict=True):
        pkgs_b += struct.pack(
            ">IIIIIBBHII",
            sref(row["id"]),
            sref(row["name"]),
            sref(row["summary"]),
            row["first"],
            row["count"],
            row["kind"],
            1 if row["game"] != NONE else 0,
            0,
            cat_off,
            row["game"],
        )

    # VERS
    vers_b = bytearray()
    for v in vers_rows:
        s = v["summary"]
        vers_b += struct.pack(
            ">IIIIII32sIIIIHBBIIIII",
            v["pkg"],
            sref(v["upstream"]),
            v["epoch"],
            v["revision"],
            sref(v["path"]),
            v["size"],
            v["sha"],
            v["first_dep"],
            v["dep_count"],
            v["first_prov"],
            v["prov_count"],
            s.min_os,
            s.chipset_mask,
            s.compat_flags,
            s.cpu_features,
            s.cpu_models,
            s.min_chip_kib,
            s.min_fast_kib,
            v["flags"],
        )

    # DEPS
    deps_b = bytearray()
    for kind_i, op_i, clause_i, alt_i, target, ver in deps_rows:
        deps_b += struct.pack(">BBHHHII", kind_i, op_i, clause_i, alt_i, 0, sref(target), sref(ver))

    # PROV + VIDX
    prov_b = bytearray()
    for vi, target, ver in prov_rows:
        prov_b += struct.pack(">III", vi, sref(target), sref(ver))
    vidx = sorted(
        range(len(prov_rows)),
        key=lambda i: (
            prov_rows[i][1].encode("utf-8"),
            pkg_rows[vers_rows[prov_rows[i][0]]["pkg"]]["id"].encode("utf-8"),
            prov_rows[i][0],
            i,
        ),
    )
    vidx_b = bytearray()
    for i in vidx:
        vidx_b += struct.pack(">II", sref(prov_rows[i][1]), prov_rows[i][0])

    # GAME
    game_b = bytearray()
    for g in games:
        game_b += struct.pack(
            ">IIIIIIIHBBBBHIIII12s",
            sref(g.title),
            sref(g.alt),
            sref(g.developer),
            sref(g.publisher),
            sref(g.genres),
            sref(g.languages),
            sref(g.extra),
            g.year,
            g.players,
            g.chipset,
            g.controls,
            g.flags,
            g.whdload_min,
            g.chip_kib,
            g.fast_kib,
            g.cpu,
            g.pkg,
            b"\x00" * 12,
        )

    # SRCH
    srch_b = bytearray()
    for pi, pid in enumerate(pkg_ids):
        text = _search_text(by_pkg[pid][0].manifest.data)
        srch_b += struct.pack(">IH", pi, len(text)) + text

    sections: list[tuple[str, bytes, int, int]] = [
        ("META", bytes(meta_b), len(meta), REC_META),
        ("STRS", strs, 0, 0),
        ("PKGS", bytes(pkgs_b), len(pkg_rows), REC_PKGS),
        ("VERS", bytes(vers_b), len(vers_rows), REC_VERS),
        ("DEPS", bytes(deps_b), len(deps_rows), REC_DEPS),
    ]
    if prov_rows:
        sections.append(("PROV", bytes(prov_b), len(prov_rows), REC_PROV))
        sections.append(("VIDX", bytes(vidx_b), len(prov_rows), REC_VIDX))
    if cat_list:
        sections.append(("CATL", bytes(catl_b), 0, 0))
    if games:
        sections.append(("GAME", bytes(game_b), len(games), REC_GAME))
    sections.append(("SRCH", bytes(srch_b), 0, 0))

    dir_off = HEADER_SIZE
    pos = dir_off + DIR_ENTRY * len(sections)
    directory = bytearray()
    body = bytearray()
    for name, data, count, rsize in sections:
        pos = _align4(pos)
        start = HEADER_SIZE + DIR_ENTRY * len(sections) + len(body)
        body += b"\x00" * (pos - start)
        directory += struct.pack(">4sIIII", name.encode("ascii"), pos, len(data), count, rsize)
        body += data
        pos += len(data)
    total = HEADER_SIZE + len(directory) + len(body)
    if total > 0xFFFFFFFF:
        raise AgixError("index larger than 4 GiB")
    header = struct.pack(
        ">4sHHIIIIII", MAGIC, MAJOR, MINOR, HEADER_SIZE, total, len(sections), dir_off, 0, 0
    )
    return header + bytes(directory) + bytes(body)


def _cmp_newest_first(a: Version, b: Version) -> int:
    return -compare_versions(a, b)


_NEWEST_FIRST = functools.cmp_to_key(_cmp_newest_first)


def _newest_first_key(r: AgixRelease) -> Any:
    return _NEWEST_FIRST(r.manifest.version)


# =============================================================================
# Reader
# =============================================================================


@dataclass
class Section:
    type: str
    offset: int
    length: int
    count: int
    record_size: int


@dataclass
class ValidationError:
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class AgixInvalid(AgixError):
    def __init__(self, errors: list[ValidationError]) -> None:
        super().__init__("; ".join(str(e) for e in errors[:5]))
        self.errors = errors


@dataclass
class Package:
    index: int
    id: str
    name: str
    summary: str
    first_version: int
    version_count: int
    kind: int
    flags: int
    categories_offset: int
    game: int


@dataclass
class VersionRec:
    index: int
    package: int
    upstream: str | None
    epoch: int
    revision: int
    manifest_path: str | None
    manifest_size: int
    manifest_sha256: bytes
    first_dep: int
    dep_count: int
    first_provide: int
    provide_count: int
    min_os: int
    chipset_mask: int
    compat_flags: int
    cpu_features: int
    cpu_models: int
    min_chip_kib: int
    min_fast_kib: int
    flags: int

    def full_version(self) -> str:
        up = self.upstream if self.upstream is not None else "?"
        base = up if self.epoch == 0 else f"{self.epoch}:{up}"
        return f"{base}_{self.revision}"


@dataclass
class DepRec:
    kind: int
    op: int
    clause: int
    alt: int
    reserved: int
    target: int
    version: int


@dataclass
class ProvRec:
    version: int
    target: int
    vers: int


@dataclass
class GameRec:
    title: int
    alt: int
    developer: int
    publisher: int
    genres: int
    languages: int
    extra: int
    year: int
    players: int
    chipset: int
    controls: int
    flags: int
    whdload_min: int
    chip_kib: int
    fast_kib: int
    cpu: int
    package: int
    reserved: bytes


@dataclass
class AgixIndex:
    data: bytes
    major: int
    minor: int
    header_size: int
    sections: dict[str, Section] = field(default_factory=dict)
    section_list: list[Section] = field(default_factory=list)

    # -- low level ---------------------------------------------------------
    def sec_bytes(self, name: str) -> bytes:
        s = self.sections[name]
        return self.data[s.offset : s.offset + s.length]

    def string(self, ref: int) -> str | None:
        if ref == NONE:
            return None
        b = self._string_bytes(ref)
        return b.decode("utf-8", errors="replace")

    def _string_bytes(self, ref: int) -> bytes:
        strs = self.sections["STRS"]
        if ref + 2 > strs.length:
            raise AgixError(f"strref {ref} out of bounds")
        (n,) = struct.unpack_from(">H", self.data, strs.offset + ref)
        if ref + 2 + n > strs.length:
            raise AgixError(f"strref {ref} length out of bounds")
        return self.data[strs.offset + ref + 2 : strs.offset + ref + 2 + n]

    def count(self, name: str) -> int:
        s = self.sections.get(name)
        return s.count if s else 0

    def _rec(self, name: str, i: int) -> int:
        s = self.sections[name]
        if not 0 <= i < s.count:
            raise AgixError(f"{name} record {i} out of range")
        return s.offset + i * s.record_size

    # -- records -----------------------------------------------------------
    def meta(self) -> list[tuple[str | None, str | None]]:
        out = []
        for i in range(self.count("META")):
            k, v = struct.unpack_from(">II", self.data, self._rec("META", i))
            out.append((self.string(k), self.string(v)))
        return out

    def meta_dict(self) -> dict[str, str]:
        return {k: v for k, v in self.meta() if k is not None and v is not None}

    def package(self, i: int) -> Package:
        f = struct.unpack_from(">IIIIIBBHII", self.data, self._rec("PKGS", i))
        return Package(
            i,
            self.string(f[0]) or "",
            self.string(f[1]) or "",
            self.string(f[2]) or "",
            f[3],
            f[4],
            f[5],
            f[6],
            f[8],
            f[9],
        )

    def packages(self) -> list[Package]:
        return [self.package(i) for i in range(self.count("PKGS"))]

    def version(self, i: int) -> VersionRec:
        off = self._rec("VERS", i)
        f = struct.unpack_from(">IIIIII32sIIIIHBBIIIII", self.data, off)
        return VersionRec(
            i,
            f[0],
            self.string(f[1]),
            f[2],
            f[3],
            self.string(f[4]),
            f[5],
            f[6],
            f[7],
            f[8],
            f[9],
            f[10],
            f[11],
            f[12],
            f[13],
            f[14],
            f[15],
            f[16],
            f[17],
            f[18],
        )

    def dep(self, i: int) -> DepRec:
        return DepRec(*struct.unpack_from(">BBHHHII", self.data, self._rec("DEPS", i)))

    def prov(self, i: int) -> ProvRec:
        return ProvRec(*struct.unpack_from(">III", self.data, self._rec("PROV", i)))

    def vidx(self, i: int) -> tuple[int, int]:
        a, b = struct.unpack_from(">II", self.data, self._rec("VIDX", i))
        return a, b

    def game(self, i: int) -> GameRec:
        f = struct.unpack_from(">IIIIIIIHBBBBHIIII12s", self.data, self._rec("GAME", i))
        return GameRec(*f)

    def categories(self, offset: int) -> list[str]:
        if offset == NONE or "CATL" not in self.sections:
            return []
        catl = self.sec_bytes("CATL")
        (total,) = struct.unpack_from(">H", catl, 0)
        (n,) = struct.unpack_from(">H", catl, offset)
        out = []
        for j in range(n):
            (num,) = struct.unpack_from(">H", catl, offset + 2 + 2 * j)
            if num >= total:
                raise AgixError("category number out of range")
            (ref,) = struct.unpack_from(">I", catl, 2 + 4 * num)
            out.append(self.string(ref) or "")
        return out

    def search_entries(self) -> list[tuple[int, bytes]]:
        if "SRCH" not in self.sections:
            return []
        b = self.sec_bytes("SRCH")
        out = []
        pos = 0
        while pos < len(b):
            if pos + 6 > len(b):
                raise AgixError("truncated SRCH entry")
            pi, n = struct.unpack_from(">IH", b, pos)
            if pos + 6 + n > len(b):
                raise AgixError("SRCH entry overruns section")
            out.append((pi, b[pos + 6 : pos + 6 + n]))
            pos += 6 + n
        return out

    def find(self, pkg_id: str) -> Package | None:
        """Binary search in PKGS by ID bytes."""
        key = pkg_id.encode("utf-8")
        lo, hi = 0, self.count("PKGS")
        while lo < hi:
            mid = (lo + hi) // 2
            (ref,) = struct.unpack_from(">I", self.data, self._rec("PKGS", mid))
            cur = self._string_bytes(ref)
            if cur == key:
                return self.package(mid)
            if cur < key:
                lo = mid + 1
            else:
                hi = mid
        return None

    def providers(self, target: str) -> list[int]:
        """Version indices providing ``target`` (binary search in VIDX)."""
        if "VIDX" not in self.sections:
            return []
        key = target.encode("utf-8")
        n = self.count("VIDX")
        lo, hi = 0, n
        while lo < hi:
            mid = (lo + hi) // 2
            ref, _ = self.vidx(mid)
            if self._string_bytes(ref) < key:
                lo = mid + 1
            else:
                hi = mid
        out = []
        while lo < n:
            ref, vi = self.vidx(lo)
            if self._string_bytes(ref) != key:
                break
            out.append(vi)
            lo += 1
        return out


def _parse_structure(data: bytes, errors: list[ValidationError]) -> AgixIndex | None:
    def err(code: str, msg: str) -> None:
        errors.append(ValidationError(code, msg))

    if len(data) < HEADER_SIZE:
        err("TRUNCATED", f"file is {len(data)} bytes, shorter than the 32-byte header")
        return None
    magic, major, minor, hsize, fsize, scount, doff, flags, _res = struct.unpack_from(
        ">4sHHIIIIII", data, 0
    )
    if magic != MAGIC:
        err("MAGIC", f"bad magic {magic!r}")
        return None
    if major != MAJOR:
        err("MAJOR", f"unsupported major version {major}")
        return None
    if hsize < HEADER_SIZE:
        err("HEADER_SIZE", f"header_size {hsize} < 32")
        return None
    if fsize != len(data):
        err("FILE_SIZE", f"file_size field {fsize} != actual size {len(data)}")
        return None
    if hsize > fsize:
        err("HEADER_SIZE", "header_size beyond end of file")
        return None
    if flags != 0:
        err("FLAGS", f"unknown header flags 0x{flags:08x}")
        return None
    if not 1 <= scount <= MAX_SECTIONS:
        err("SECTION_COUNT", f"section_count {scount} not in 1..4096")
        return None
    dir_end = doff + scount * DIR_ENTRY
    if doff < hsize or dir_end > fsize:
        err("DIR_BOUNDS", f"section directory [{doff},{dir_end}) outside [{hsize},{fsize}]")
        return None
    idx = AgixIndex(data, major, minor, hsize)
    for i in range(scount):
        t, off, ln, cnt, rs = struct.unpack_from(">4sIIII", data, doff + i * DIR_ENTRY)
        try:
            tname = t.decode("ascii")
        except UnicodeDecodeError:
            tname = t.hex()
        sec = Section(tname, off, ln, cnt, rs)
        idx.section_list.append(sec)
    ranges: list[tuple[int, int, str]] = [(doff, dir_end, "<directory>")]
    for sec in idx.section_list:
        if sec.offset % 4:
            err("SECTION_ALIGN", f"section {sec.type} at offset {sec.offset} is not 4-byte aligned")
            return None
        if sec.offset < hsize or sec.offset + sec.length > fsize:
            err(
                "SECTION_BOUNDS",
                f"section {sec.type} [{sec.offset},{sec.offset + sec.length}) outside [{hsize},{fsize}]",
            )
            return None
        if sec.type in idx.sections:
            err("SECTION_DUPLICATE", f"section {sec.type} appears twice")
            return None
        if sec.length:
            ranges.append((sec.offset, sec.offset + sec.length, sec.type))
        if sec.type in RECORD_SIZES:
            need = RECORD_SIZES[sec.type]
            if sec.record_size < need:
                err("RECORD_SIZE", f"{sec.type} record_size {sec.record_size} < {need}")
                return None
            prod = sec.count * sec.record_size
            if prod > 0xFFFFFFFF or prod != sec.length:
                err("RECORD_COUNT", f"{sec.type}: count × record_size != length")
                return None
        idx.sections[sec.type] = sec
    ranges.sort()
    for (a0, a1, an), (b0, b1, bn) in zip(ranges, ranges[1:], strict=False):
        if b0 < a1:
            err("SECTION_OVERLAP", f"{an} [{a0},{a1}) overlaps {bn} [{b0},{b1})")
            return None
    for req in REQUIRED:
        if req not in idx.sections:
            err("SECTION_MISSING", f"required section {req} missing")
            return None
    return idx


def validate_agix(
    data: bytes, strict: bool = True
) -> tuple[AgixIndex | None, list[ValidationError]]:
    """Validate per SPEC-002 §6.11; ``strict`` adds the tool-only checks (`agix verify`)."""
    errors: list[ValidationError] = []
    idx = _parse_structure(data, errors)
    if idx is None:
        return None, errors

    def err(code: str, msg: str) -> None:
        errors.append(ValidationError(code, msg))

    strs = idx.sections["STRS"]
    boundaries: set[int] | None = None
    if strict:
        boundaries = set()
        pos = 0
        sb = idx.sec_bytes("STRS")
        prev: bytes | None = None
        if sb[:2] != b"\x00\x00":
            err("STRS_EMPTY", "STRS entry at offset 0 is not the empty string")
        while pos < len(sb):
            if pos + 2 > len(sb):
                err("STRS_TRUNCATED", "STRS ends inside an entry header")
                break
            (n,) = struct.unpack_from(">H", sb, pos)
            if pos + 2 + n > len(sb):
                err("STRS_TRUNCATED", "STRS entry overruns the section")
                break
            s = sb[pos + 2 : pos + 2 + n]
            try:
                s.decode("utf-8")
            except UnicodeDecodeError:
                err("STRS_UTF8", f"string at {pos} is not UTF-8")
            if b"\x00" in s:
                err("STRS_NUL", f"string at {pos} contains NUL")
            if pos > 0 and prev is not None and s <= prev:
                err("STRS_ORDER", f"string at {pos} not in ascending order / duplicate")
            boundaries.add(pos)
            prev = s
            pos += 2 + n

    def chk(ref: int, what: str, allow_none: bool = True) -> bool:
        if ref == NONE:
            if not allow_none:
                err("STRREF", f"{what}: NONE not allowed")
                return False
            return True
        if ref + 2 > strs.length:
            err("STRREF", f"{what}: strref {ref} out of bounds")
            return False
        (n,) = struct.unpack_from(">H", data, strs.offset + ref)
        if ref + 2 + n > strs.length:
            err("STRREF", f"{what}: strref {ref} string overruns STRS")
            return False
        if boundaries is not None and ref not in boundaries:
            err("STRREF_BOUNDARY", f"{what}: strref {ref} is not an entry boundary")
            return False
        return True

    # 2. strrefs in every record
    n_meta = idx.count("META")
    for i in range(n_meta):
        k, v = struct.unpack_from(">II", data, idx._rec("META", i))
        chk(k, f"META[{i}].key", False)
        chk(v, f"META[{i}].value", False)
    n_pkgs, n_vers, n_deps = idx.count("PKGS"), idx.count("VERS"), idx.count("DEPS")
    n_prov = idx.count("PROV")
    for i in range(n_pkgs):
        off = idx._rec("PKGS", i)
        for j, nm in enumerate(("id", "name", "summary")):
            (r,) = struct.unpack_from(">I", data, off + 4 * j)
            chk(r, f"PKGS[{i}].{nm}", False)
    for i in range(n_vers):
        off = idx._rec("VERS", i)
        (r1,) = struct.unpack_from(">I", data, off + 4)
        (r2,) = struct.unpack_from(">I", data, off + 16)
        chk(r1, f"VERS[{i}].upstream", False)
        chk(r2, f"VERS[{i}].manifest_path", False)
    for i in range(n_deps):
        d = idx.dep(i)
        chk(d.target, f"DEPS[{i}].target", False)
        chk(d.version, f"DEPS[{i}].version")
    for i in range(n_prov):
        p = idx.prov(i)
        chk(p.target, f"PROV[{i}].target", False)
        chk(p.vers, f"PROV[{i}].version")
    for i in range(idx.count("VIDX")):
        r, _ = idx.vidx(i)
        chk(r, f"VIDX[{i}].target", False)
    for i in range(idx.count("GAME")):
        g = idx.game(i)
        for nm in ("title", "alt", "developer", "publisher", "genres", "languages", "extra"):
            chk(getattr(g, nm), f"GAME[{i}].{nm}")
    if errors:
        return idx, errors

    # 3. PKGS order, version ranges
    prev_id: bytes | None = None
    expect_first = 0
    for i in range(n_pkgs):
        off = idx._rec("PKGS", i)
        (ref,) = struct.unpack_from(">I", data, off)
        cur = idx._string_bytes(ref)
        if prev_id is not None and not cur > prev_id:
            err("PKGS_ORDER", f"PKGS[{i}] {cur!r} not strictly after {prev_id!r}")
            return idx, errors
        prev_id = cur
        p = idx.package(i)
        end = p.first_version + p.version_count
        if p.version_count < 1:
            err("VERS_RANGE", f"PKGS[{i}] has version_count 0")
            return idx, errors
        if end > 0xFFFFFFFF or end > n_vers:
            err(
                "VERS_RANGE",
                f"PKGS[{i}] versions [{p.first_version},{end}) exceed VERS.count {n_vers}",
            )
            return idx, errors
        if p.first_version != expect_first:
            err("VERS_RANGE", f"PKGS[{i}] version range not contiguous/in order")
            return idx, errors
        expect_first = end
        for vi in range(p.first_version, end):
            v = idx.version(vi)
            if v.package != i:
                err("VERS_BACKREF", f"VERS[{vi}].package = {v.package}, expected {i}")
        if p.kind > 3:
            err("ENUM", f"PKGS[{i}].kind {p.kind} out of range")
        if p.categories_offset != NONE:
            if "CATL" not in idx.sections:
                err("CATL_REF", f"PKGS[{i}] references CATL but there is none")
            else:
                _check_catl_list(idx, p.categories_offset, f"PKGS[{i}]", err)
        if p.game != NONE:
            if p.game >= idx.count("GAME"):
                err("GAME_REF", f"PKGS[{i}].game {p.game} out of range")
            elif strict and idx.game(p.game).package != i:
                err("GAME_BACKREF", f"GAME[{p.game}].package != {i}")
        if strict:
            if (p.flags & 1) != (1 if p.game != NONE else 0):
                err("PKGS_FLAGS", f"PKGS[{i}] flag bit0 inconsistent with game reference")
            if p.flags & ~1:
                err("PKGS_FLAGS", f"PKGS[{i}] unknown flag bits")
        if strict and end > p.first_version:
            for vi in range(p.first_version, end - 1):
                a, b = idx.version(vi), idx.version(vi + 1)
                va = Version(a.epoch, a.upstream or "0", a.revision)
                vb = Version(b.epoch, b.upstream or "0", b.revision)
                try:
                    if compare_versions(va, vb) <= 0:
                        err("VERS_ORDER", f"VERS[{vi}] not newer than VERS[{vi + 1}]")
                except ValueError:
                    err("VERS_VERSION", f"VERS[{vi}] has an invalid version")
    if expect_first != n_vers:
        err("VERS_RANGE", "VERS records not covered by package ranges")

    # 4. deps / provides ranges and enums
    expect_dep = 0
    expect_prov = 0
    for vi in range(n_vers):
        v = idx.version(vi)
        if v.first_dep + v.dep_count > min(n_deps, 0xFFFFFFFF):
            err("DEPS_RANGE", f"VERS[{vi}] deps exceed DEPS.count")
            continue
        if v.first_provide + v.provide_count > n_prov:
            err("PROV_RANGE", f"VERS[{vi}] provides exceed PROV.count")
            continue
        if strict:
            if v.first_dep != expect_dep:
                err("DEPS_RANGE", f"VERS[{vi}].first_dep not contiguous")
            if v.first_provide != expect_prov:
                err("PROV_RANGE", f"VERS[{vi}].first_provide not contiguous")
            if v.chipset_mask & ~7 or v.compat_flags & ~3 or v.cpu_features & ~0x3F:
                err("ENUM", f"VERS[{vi}] unknown summary bits")
            if v.cpu_models & ~0x3F or v.flags & ~3:
                err("ENUM", f"VERS[{vi}] unknown bits")
            _check_dep_order(idx, v, err)
            for pi in range(v.first_provide, v.first_provide + v.provide_count):
                if idx.prov(pi).version != vi:
                    err("PROV_BACKREF", f"PROV[{pi}].version != {vi}")
        expect_dep = v.first_dep + v.dep_count
        expect_prov = v.first_provide + v.provide_count
    for i in range(n_deps):
        d = idx.dep(i)
        if d.kind > 4 or d.op > 6:
            err("ENUM", f"DEPS[{i}] kind/op out of range")
        if (d.op == 0) != (d.version == NONE):
            err("DEPS_VERSION", f"DEPS[{i}]: version must be NONE iff op is 0")
        if strict and d.reserved:
            err("RESERVED", f"DEPS[{i}] reserved field not zero")
    if strict and (expect_dep != n_deps or expect_prov != n_prov):
        err("DEPS_RANGE", "DEPS/PROV records not covered by version ranges")
    for i in range(n_prov):
        if idx.prov(i).version >= n_vers:
            err("PROV_RANGE", f"PROV[{i}].version out of range")

    # 5. VIDX, CATL, GAME, SRCH
    if "VIDX" in idx.sections:
        n_vidx = idx.count("VIDX")
        if strict and n_vidx != n_prov:
            err("VIDX_COUNT", "VIDX must have one record per PROV record")
        prev_key: tuple[bytes, bytes, int] | None = None
        for i in range(n_vidx):
            ref, vi = idx.vidx(i)
            if vi >= n_vers:
                err("VIDX_RANGE", f"VIDX[{i}] version index out of range")
                continue
            if strict:
                pkg = idx.package(idx.version(vi).package)
                key = (idx._string_bytes(ref), pkg.id.encode("utf-8"), vi)
                if prev_key is not None and key < prev_key:
                    err("VIDX_ORDER", f"VIDX[{i}] out of order")
                prev_key = key
                v = idx.version(vi)
                provided = {
                    idx.prov(p).target
                    for p in range(v.first_provide, v.first_provide + v.provide_count)
                }
                if ref not in provided and not any(
                    idx._string_bytes(t) == idx._string_bytes(ref) for t in provided
                ):
                    err("VIDX_REF", f"VIDX[{i}] target not provided by VERS[{vi}]")
    elif strict and n_prov:
        err("VIDX_MISSING", "PROV present without VIDX")
    if "CATL" in idx.sections:
        catl = idx.sec_bytes("CATL")
        if len(catl) < 2:
            err("CATL_BOUNDS", "CATL too short")
        else:
            (total,) = struct.unpack_from(">H", catl, 0)
            if 2 + 4 * total > len(catl):
                err("CATL_BOUNDS", "CATL category table overruns the section")
            else:
                for j in range(total):
                    (ref,) = struct.unpack_from(">I", catl, 2 + 4 * j)
                    chk(ref, f"CATL category {j}", False)
    for gi in range(idx.count("GAME")):
        g = idx.game(gi)
        if g.package >= n_pkgs:
            err("GAME_RANGE", f"GAME[{gi}].package out of range")
        elif strict and idx.package(g.package).game != gi:
            err("GAME_BACKREF", f"PKGS[{g.package}].game != {gi}")
        if strict and (
            g.reserved != b"\x00" * 12 or g.flags & ~3 or g.chipset & ~15 or g.controls & ~31
        ):
            err("GAME_FIELDS", f"GAME[{gi}] reserved/unknown bits set")
    if "SRCH" in idx.sections:
        b = idx.sec_bytes("SRCH")
        pos = 0
        last = -1
        while pos < len(b):
            if pos + 6 > len(b):
                err("SRCH_BOUNDS", "truncated SRCH entry")
                break
            pi, n = struct.unpack_from(">IH", b, pos)
            if pi >= n_pkgs:
                err("SRCH_RANGE", f"SRCH entry for package {pi} out of range")
            if strict and pi <= last:
                err("SRCH_ORDER", "SRCH entries not in package order")
            last = pi
            if pos + 6 + n > len(b):
                err("SRCH_BOUNDS", "SRCH entry overruns the section")
                break
            pos += 6 + n

    if strict:
        keys = []
        for i in range(n_meta):
            k, _ = struct.unpack_from(">II", data, idx._rec("META", i))
            keys.append(idx._string_bytes(k))
        if keys != sorted(keys) or len(set(keys)) != len(keys):
            err("META_ORDER", "META not sorted by key / duplicate keys")
        for req in (b"repository", b"sequence", b"generator"):
            if req not in keys:
                err("META_KEY", f"META key {req.decode()} missing")
    return idx, errors


def _check_catl_list(idx: AgixIndex, off: int, what: str, err: Any) -> None:
    catl = idx.sections["CATL"]
    if off + 2 > catl.length:
        err("CATL_BOUNDS", f"{what}: category list offset out of bounds")
        return
    (n,) = struct.unpack_from(">H", idx.data, catl.offset + off)
    if off + 2 + 2 * n > catl.length:
        err("CATL_BOUNDS", f"{what}: category list overruns CATL")
        return
    (total,) = struct.unpack_from(">H", idx.data, catl.offset)
    for j in range(n):
        (num,) = struct.unpack_from(">H", idx.data, catl.offset + off + 2 + 2 * j)
        if num >= total:
            err("CATL_RANGE", f"{what}: category number {num} >= {total}")


def _check_dep_order(idx: AgixIndex, v: VersionRec, err: Any) -> None:
    prev: tuple[int, int, int] | None = None
    prev_target: int | None = None
    for i in range(v.first_dep, v.first_dep + v.dep_count):
        d = idx.dep(i)
        key = (d.kind, d.clause, d.alt)
        if prev is not None:
            if key < prev:
                err("DEPS_ORDER", f"DEPS[{i}] out of order")
                return
            if key == prev:
                if d.target != prev_target or d.op == 0:
                    err("DEPS_ORDER", f"DEPS[{i}]: records of one alternative differ in target")
            elif d.kind == prev[0] and d.clause == prev[1]:
                if d.alt != prev[2] + 1:
                    err("DEPS_ORDER", f"DEPS[{i}]: alternatives not consecutive")
            elif d.kind == prev[0]:
                if d.clause != prev[1] + 1 or d.alt != 0:
                    err("DEPS_ORDER", f"DEPS[{i}]: clauses not consecutive")
            elif d.clause != 0 or d.alt != 0:
                err("DEPS_ORDER", f"DEPS[{i}]: clause/alt must restart at 0")
        elif d.clause != 0 or d.alt != 0:
            err("DEPS_ORDER", f"DEPS[{i}]: first record must have clause 0, alt 0")
        prev = key
        prev_target = d.target


def read_agix(data: bytes, strict: bool = True) -> AgixIndex:
    idx, errors = validate_agix(data, strict=strict)
    if errors or idx is None:
        raise AgixInvalid(errors)
    return idx


# =============================================================================
# Canonical dump (Appendix A)
# =============================================================================


def _esc(s: str | None) -> str:
    if s is None:
        return "?"
    out = []
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif o < 0x20:
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


def _list(s: str | None, sep: str) -> str:
    return "?" if s is None else _esc(s.replace("\n", sep))


def dump(idx: AgixIndex) -> str:
    lines: list[str] = [f"agix {idx.major}.{idx.minor}"]

    def line(*fields: object) -> None:
        lines.append("\t".join(str(f) for f in fields))

    for k, v in idx.meta():
        line("meta", _esc(k), _esc(v))
    n_vers = 0
    for p in idx.packages():
        cats = ",".join(_esc(c) for c in idx.categories(p.categories_offset))
        line("pkg", _esc(p.id), KINDS[p.kind], _esc(p.name), _esc(p.summary), cats)
        if p.game != NONE:
            g = idx.game(p.game)
            line(
                "game",
                _esc(p.id),
                _esc(idx.string(g.title)),
                _list(idx.string(g.alt), ";"),
                _esc(idx.string(g.developer)),
                _esc(idx.string(g.publisher)),
                _list(idx.string(g.genres), ","),
                _list(idx.string(g.languages), ","),
                g.year,
                g.players,
                g.chipset,
                g.controls,
                g.flags,
                g.whdload_min,
                g.chip_kib,
                g.fast_kib,
                g.cpu,
            )
        for vi in range(p.first_version, p.first_version + p.version_count):
            v = idx.version(vi)
            n_vers += 1
            fv = _esc(v.full_version())
            line(
                "ver",
                _esc(p.id),
                fv,
                _esc(v.manifest_path),
                v.manifest_size,
                v.manifest_sha256.hex(),
                v.min_os,
                v.chipset_mask,
                v.compat_flags,
                v.cpu_features,
                v.cpu_models,
                v.min_chip_kib,
                v.min_fast_kib,
                v.flags,
            )
            for di in range(v.first_dep, v.first_dep + v.dep_count):
                d = idx.dep(di)
                ver = idx.string(d.version)
                line(
                    "dep",
                    _esc(p.id),
                    fv,
                    DEP_KINDS[d.kind],
                    d.clause,
                    d.alt,
                    _esc(idx.string(d.target)),
                    OPS[d.op],
                    "-" if ver is None else _esc(ver),
                )
            for pi in range(v.first_provide, v.first_provide + v.provide_count):
                pr = idx.prov(pi)
                ver = idx.string(pr.vers)
                line(
                    "prov",
                    _esc(p.id),
                    fv,
                    _esc(idx.string(pr.target)),
                    "-" if ver is None else _esc(ver),
                )
    for pi, text in idx.search_entries():
        pid = idx.package(pi).id
        line("srch", _esc(pid), _esc(text.decode("utf-8", errors="replace")))
    line("end", idx.count("PKGS"), n_vers)
    return "\n".join(lines) + "\n"
