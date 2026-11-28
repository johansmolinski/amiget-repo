# SPDX-License-Identifier: GPL-3.0-or-later
"""Aminet importer: readme/index parsing and draft manifest generation.

What Aminet provides (investigated 2026-11-28, see docs/data-sources.md):

* ``/RECENT`` — plain-text list of recent uploads, same line format as ``/INDEX``:
  ``name  dir  size  age  description``;
* ``/INDEX`` — the full index in that format (several MiB);
* ``/<dir>/<name>.readme`` — per-archive readme with ``Key: value`` headers
  (``Short``, ``Author``, ``Uploader``, ``Type``, ``Version``, ``Replaces``,
  ``Architecture``, ``Requires``, ``Distribution``, ``URL``, ``Kurz`` ...),
  a blank line, then free text;
* ``/<dir>/<name>`` — the archive itself.

Generated manifests are always ``quality: "draft"`` and never contain install
steps; suggested steps go to ``x-amiget-import``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..archive.inspect import ArchiveError, inspect_archive
from ..version import is_valid_upstream
from .http import FetchError, PoliteFetcher

__all__ = [
    "IndexEntry",
    "Readme",
    "draft_manifest",
    "guess_requirements",
    "parse_index",
    "parse_readme",
    "run_import",
]

KNOWN_HEADERS = (
    "short",
    "author",
    "uploader",
    "type",
    "version",
    "replaces",
    "architecture",
    "requires",
    "distribution",
    "url",
    "kurz",
    "email",
)


@dataclass
class Readme:
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""


def parse_readme(text: str) -> Readme:
    """Parse an Aminet ``.readme``: ``Key: value`` header lines up to the first blank line."""
    r = Readme()
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    last: str | None = None
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            break
        m = re.match(r"^([A-Za-z][A-Za-z-]*):\s*(.*)$", line)
        if m and (m.group(1).lower() in KNOWN_HEADERS or last is None or not line[:1].isspace()):
            key = m.group(1).lower()
            r.headers[key] = m.group(2).strip()
            last = key
        elif last and line[:1].isspace():
            r.headers[last] = (r.headers[last] + " " + line.strip()).strip()
        else:
            break
        i += 1
    r.body = "\n".join(lines[i:]).strip("\n")
    return r


@dataclass
class IndexEntry:
    name: str
    dir: str
    size: str
    age: str
    description: str

    @property
    def path(self) -> str:
        return f"{self.dir}/{self.name}"


_INDEX_RE = re.compile(r"^(\S+)\s+([a-z0-9]+/[a-z0-9]+)\s+(\d+(?:\.\d+)?[KMG]?)\s+(\d+)\s?(.*)$")


def parse_index(text: str) -> list[IndexEntry]:
    """Parse the RECENT/INDEX format; header lines starting with '|' are skipped."""
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip() or line.startswith("|"):
            continue
        m = _INDEX_RE.match(line)
        if m:
            out.append(
                IndexEntry(m.group(1), m.group(2), m.group(3), m.group(4), m.group(5).strip())
            )
    return out


def _sanitize_id(stem: str) -> str:
    s = re.sub(r"[^a-z0-9.+-]+", "-", stem.lower()).strip("-.+")
    s = re.sub(r"-{2,}", "-", s)
    if not s or not s[0].isalnum():
        s = "pkg-" + s
    return s[:64]


def normalize_version(v: str | None) -> str | None:
    if not v:
        return None
    v = v.strip().split()[0].lstrip("vV")
    v = v.replace("_", ".")
    return v if is_valid_upstream(v) else None


def guess_requirements(readme: Readme) -> dict[str, Any]:
    """Heuristic suggestions from Requires/Architecture. Never authoritative."""
    text = (
        " ".join(readme.headers.get(k, "") for k in ("requires", "architecture"))
        + " "
        + readme.body[:4000]
    )
    low = text.lower()
    out: dict[str, Any] = {}
    conds: list[dict[str, Any]] = []
    os_map = {
        "1.3": 34,
        "2.0": 36,
        "2.04": 37,
        "2.1": 38,
        "3.0": 39,
        "3.1": 40,
        "3.5": 44,
        "3.9": 45,
        "3.2": 47,
    }
    m = re.search(
        r"(?:os|kickstart|amigaos|workbench)\s*v?(\d\.\d+)\s*(?:\+|or (?:higher|better|later))?",
        low,
    )
    if m and m.group(1) in os_map:
        conds.append({"os": f">= {os_map[m.group(1)]}"})
    m = re.search(r"m68k-amigaos\s*>=\s*(\d\.\d+)", low)
    if m and m.group(1) in os_map:
        conds.append({"os": f">= {os_map[m.group(1)]}"})
    if re.search(r"\b(68020|020\+|68020\+|mc68020)\b", low):
        conds.append({"cpu_feature": "isa020"})
    if re.search(r"\b(fpu|68881|68882)\b", low):
        conds.append({"cpu_feature": "fpu"})
    if re.search(r"\baga\b", low):
        conds.append({"chipset": ["aga"]})
    if conds:
        uniq = []
        for c in conds:
            if c not in uniq:
                uniq.append(c)
        out["requires"] = uniq[0] if len(uniq) == 1 else {"all": uniq}
    deps = []
    for word, pkg in (
        ("mui", "mui"),
        ("reqtools", "reqtools"),
        ("bsdsocket", "api:bsdsocket"),
        ("amissl", "amissl"),
        ("xadmaster", "xadmaster"),
        ("guigfx", "guigfx"),
    ):
        if re.search(rf"\b{word}", low):
            deps.append(pkg)
    if deps:
        out["depends"] = deps
    arch = readme.headers.get("architecture", "").lower()
    if (
        arch
        and "m68k" not in arch
        and any(x in arch for x in ("ppc", "os4", "aros", "morphos", "x86", "i386"))
    ):
        out["not_m68k"] = True
    return out


def _license(dist: str | None) -> dict[str, Any]:
    if not dist:
        return {"name": "Unknown (see readme)", "redistributable": False}
    name = dist.strip()[:128]
    lic: dict[str, Any] = {"name": name, "redistributable": False}
    low = name.lower()
    spdx = None
    if "gpl" in low and "lgpl" not in low:
        spdx = "GPL-2.0-or-later" if "2" in low else None
    elif low in ("public domain", "pd"):
        spdx = None
    if spdx:
        lic["spdx"] = spdx
    lic["notes"] = (
        "Imported from the Aminet Distribution: header; redistribution by amiget not yet evaluated."
    )
    return lic


def suggest_install(inspection: dict[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for lib in inspection.get("libraries", []):
        steps.append({"op": "copy", "source": "main", "from": lib["path"], "to": "LIBS:"})
    for exe in inspection.get("executables", []):
        p = exe["path"]
        segs = p.split("/")
        if len(segs) >= 2 and segs[-2].lower() == "c":
            steps.append({"op": "copy", "source": "main", "from": p, "to": "C:"})
    return steps


def draft_manifest(
    aminet_path: str,
    readme: Readme,
    base_url: str = "https://aminet.net",
    archive: bytes | None = None,
    inspection: dict[str, Any] | None = None,
    retrieved: str | None = None,
) -> dict[str, Any]:
    dir_, _, fname = aminet_path.rpartition("/")
    stem = re.sub(r"\.(tar\.gz|[A-Za-z0-9]{1,4})$", "", fname)
    h = readme.headers
    version = normalize_version(h.get("version"))
    retrieved = retrieved or datetime.now(UTC).strftime("%Y-%m-%d")
    archive_url = f"{base_url}/{aminet_path}"
    m: dict[str, Any] = {
        "format": 1,
        "id": _sanitize_id(stem),
        "name": stem[:128],
        "version": version or "0",
        "revision": 1,
        "summary": (h.get("short") or stem)[:160].strip() or stem,
        "categories": [dir_] if re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+", dir_) else [],
        "license": _license(h.get("distribution")),
        "quality": "draft",
        "provenance": {
            "importer": "aminet",
            "source": f"{base_url}/{dir_}/{stem}.readme",
            "archive": archive_url,
            "retrieved": retrieved,
        },
    }
    if readme.body:
        m["description"] = readme.body[:8192]
    if h.get("author"):
        m["authors"] = [h["author"][:200]]
    url = h.get("url", "")
    if re.match(r"^https?://\S+$", url):
        m["homepage"] = url
    x: dict[str, Any] = {
        "aminet": {k: v for k, v in sorted(h.items())},
        "todo": [
            "review license and redistribution terms",
            "write install steps",
            "test on real hardware/emulator",
        ],
    }
    if not version:
        x["todo"].insert(0, "version unknown: set 'version' from the archive's $VER or readme")
    guess = guess_requirements(readme)
    if guess:
        x["suggested"] = guess
    if archive is not None:
        sha = hashlib.sha256(archive).hexdigest()
        kind = (
            "zip"
            if fname.lower().endswith(".zip")
            else "lha"
            if fname.lower().endswith((".lha", ".lzh"))
            else "file"
        )
        if inspection is not None and inspection.get("type") in ("lha", "zip"):
            kind = inspection["type"]
            if not fname.lower().endswith((".lha", ".lzh", ".zip")):
                x["todo"].insert(
                    0,
                    "archive is self-extracting (executable stub + LHA data); check client support",
                )
        m["sources"] = [
            {
                "id": "main",
                "kind": "url",
                "urls": [archive_url],
                "filename": fname,
                "size": len(archive),
                "sha256": sha,
                "archive": kind,
            }
        ]
    if inspection is not None:
        x["inspection"] = {
            "entry_count": inspection.get("entry_count"),
            "top_level": inspection.get("top_level"),
            "readmes": [r["path"] for r in inspection.get("readmes", [])],
            "installer_scripts": [r["path"] for r in inspection.get("installer_scripts", [])],
            "executables": [e["path"] for e in inspection.get("executables", [])],
            "libraries": [e["path"] for e in inspection.get("libraries", [])],
            "ver_strings": inspection.get("ver_strings", [])[:20],
            "unsafe_paths": inspection.get("unsafe_paths", []),
            "warnings": inspection.get("warnings", [])[:20],
        }
        steps = suggest_install(inspection)
        if steps:
            x["suggested_install"] = steps
    m["x-amiget-import"] = x
    return m


def run_import(a: argparse.Namespace) -> int:
    from ..manifest import validate_manifest

    out = Path(a.out)
    fetcher = PoliteFetcher(Path(a.cache), delay=a.delay)
    base = a.base_url.rstrip("/")
    if a.recent or a.index_file:
        if a.index_file:
            text = Path(a.index_file).read_text(encoding="latin-1")
        else:
            text = fetcher.get_bytes(f"{base}/RECENT").decode("latin-1")
        entries = parse_index(text)
        for e in entries:
            print(f"{e.path}\t{e.size}\t{e.description}")
        print(f"# {len(entries)} entries")
        if not a.paths:
            return 0
    rc = 0
    out.mkdir(parents=True, exist_ok=True)
    for p in a.paths:
        try:
            if a.local:
                readme = parse_readme(Path(p).read_text(encoding="latin-1"))
                typ = readme.headers.get("type", "misc/misc")
                apath = f"{typ}/{Path(p).name.removesuffix('.readme')}.lha"
            else:
                apath = p.strip("/")
                stem = re.sub(r"\.[A-Za-z0-9]{1,4}$", "", apath)
                readme = parse_readme(fetcher.get_bytes(f"{base}/{stem}.readme").decode("latin-1"))
            archive = None
            inspection = None
            if a.download and not a.local:
                archive = fetcher.get_bytes(f"{base}/{apath}")
                try:
                    inspection = inspect_archive(archive, apath.rsplit("/", 1)[-1])
                except ArchiveError as e:
                    print(f"{apath}: inspection failed: {e}")
            m = draft_manifest(apath, readme, base, archive, inspection)
            res = validate_manifest(m)
            name = f"{m['id']}-{m['version']}.json"
            (out / name).write_text(
                json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            if inspection is not None:
                (out / f"{m['id']}-{m['version']}.inspection.json").write_text(
                    json.dumps(inspection, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
            status = "valid draft" if res.ok else f"{len(res.errors)} validation error(s)"
            print(f"{apath}: wrote {out / name} ({status})")
            for e in res.errors:
                print(f"  {e}")
        except (FetchError, OSError) as e:
            print(f"{p}: {e}")
            rc = 1
    print(f"# http requests: {fetcher.requests}, cache hits: {fetcher.cache_hits}")
    return rc
