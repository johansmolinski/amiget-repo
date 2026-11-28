# SPDX-License-Identifier: GPL-3.0-or-later
"""whdload.de install catalogue importer (SPEC-006 §11).

Site structure (investigated 2026-11-28, see docs/data-sources.md):

* ``/download.html`` links one listing page per name range, e.g. ``games/A0-Ak.html``
  (``games/all.html`` exists but is disallowed by robots.txt and never fetched);
* each listing page has a table with one row per install: install archive link
  (``<Name>.lha``, the link text is the title), info page (``<Name>.html``),
  archive size in bytes, release date, download counter, author(s),
  Hall of Light id, Lemon Amiga id, images;
* robots.txt disallows ``/*.lha$``: install archives are therefore never
  downloaded from whdload.de by this tool, even with ``--fetch-installs``.

Imported metadata is written to ``packages/games/_imported/<name>.json``; manual
overlays in ``packages/games/<name>.json`` win field by field (applied at build).
Imported manifests are ``quality: "discovered"``: they carry no sources or install
steps (the install archive digest is unknown) and are never published by default.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ..archive.inspect import ArchiveError, inspect_archive
from .http import FetchError, PoliteFetcher

__all__ = ["InstallEntry", "game_manifest", "parse_download_page", "parse_listing", "run_import"]

_LISTING_RE = re.compile(r"^games/(?!all)[A-Za-z0-9-]+\.html$")


class _TableParser(HTMLParser):
    """Collects table rows as lists of cells; each cell keeps text and links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict[str, Any]]] = []
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None
        self._link: dict[str, str] | None = None
        self.links: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"text": "", "links": [], "header": tag == "th"}
        elif tag == "a":
            href = a.get("href", "")
            self.links.append(href)
            if self._cell is not None:
                self._link = {"href": href, "text": ""}
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link is not None and self._cell is not None:
            self._link["text"] = self._link["text"].strip()
            self._cell["links"].append(self._link)
            self._link = None
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._cell["text"] = re.sub(r"\s+", " ", self._cell["text"]).strip()
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._cell is not None:
                self._row.append(self._cell)
                self._cell = None
            self.rows.append(self._row)
            self._row = None
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"] += data
        if self._link is not None:
            self._link["text"] += data
        if self._in_title:
            self.title += data


def parse_download_page(text: str) -> list[str]:
    """Game listing page paths (relative to the site root) from ``download.html``."""
    p = _TableParser()
    p.feed(text)
    out = []
    for href in p.links:
        if _LISTING_RE.match(href) and href not in out:
            out.append(href)
    return out


@dataclass
class InstallEntry:
    install_name: str
    title: str
    archive: str
    info: str | None
    size: int | None
    date: str | None
    authors: list[str] = field(default_factory=list)
    hol: str | None = None
    lemon: str | None = None
    listing: str = ""


def _split_authors(text: str) -> list[str]:
    parts = re.split(r"\s*(?:&|,|\band\b)\s*", text)
    return [p for p in (x.strip() for x in parts) if p]


def parse_listing(text: str, listing_url: str = "") -> list[InstallEntry]:
    """Parse one games listing page. Columns are located by header text, not position."""
    p = _TableParser()
    p.feed(text)
    header: list[str] | None = None
    out: list[InstallEntry] = []
    for row in p.rows:
        if row and all(c["header"] for c in row):
            header = [c["text"].lower() for c in row]
            continue
        if header is None or len(row) < 4:
            continue
        cols = {name: row[i] for i, name in enumerate(header) if i < len(row)}
        name_cell = cols.get("name")
        if not name_cell or not name_cell["links"]:
            continue
        link = name_cell["links"][0]
        href = link["href"]
        if not href.lower().endswith(".lha"):
            continue
        install_name = urllib.parse.unquote(href.rsplit("/", 1)[-1][:-4])
        if not re.fullmatch(r"[A-Za-z0-9._+&!'()-]{1,64}", install_name):
            continue
        title = html.unescape(link["text"]) or install_name
        info_cell = cols.get("info")
        info = info_cell["links"][0]["href"] if info_cell and info_cell["links"] else None
        size_txt = (cols.get("bytes") or {}).get("text", "").replace(",", "")
        date_txt = (cols.get("date") or {}).get("text", "")
        auth = (cols.get("author / contact") or cols.get("author") or {}).get("text", "")

        def link_id(key: str, cols: dict[str, dict[str, Any]] = cols) -> str | None:
            c = cols.get(key)
            if not c:
                return None
            t = c["text"].strip()
            return t if re.fullmatch(r"[0-9]{1,9}", t) else None

        out.append(
            InstallEntry(
                install_name=install_name,
                title=title,
                archive=urllib.parse.urljoin(listing_url, href) if listing_url else href,
                info=urllib.parse.urljoin(listing_url, info) if listing_url and info else info,
                size=int(size_txt) if size_txt.isdigit() else None,
                date=date_txt if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_txt) else None,
                authors=_split_authors(html.unescape(auth)),
                hol=link_id("hol"),
                lemon=link_id("lemon"),
                listing=listing_url,
            )
        )
    return out


def package_name(install_name: str) -> str:
    s = re.sub(r"[^a-z0-9.+-]+", "-", install_name.lower())
    s = re.sub(r"^[^a-z0-9]+", "", s)  # the first character must be alphanumeric
    return s[:64] or "unnamed"


def game_manifest(e: InstallEntry, retrieved: str) -> dict[str, Any]:
    """A ``discovered`` game manifest built only from facts listed by whdload.de."""
    name = package_name(e.install_name)
    imported_fields = ["title", "whdload.install_name", "ids.whdload"]
    ids: dict[str, str] = {"whdload": e.install_name}
    if e.hol:
        ids["hol"] = e.hol
        imported_fields.append("ids.hol")
    if e.lemon:
        ids["lemon"] = e.lemon
        imported_fields.append("ids.lemon")
    version = e.date.replace("-", ".") if e.date else "0"
    m: dict[str, Any] = {
        "format": 1,
        "id": f"game:{name}",
        "kind": "game",
        "name": e.title[:128],
        "version": version,
        "revision": 1,
        "summary": f"{e.title} (WHDLoad install)"[:160],
        "categories": [],
        "license": {
            "name": "WHDLoad install: terms not yet evaluated; game data: not included",
            "redistributable": False,
        },
        "depends": ["whdload"],
        "quality": "discovered",
        "provenance": {
            "importer": "whdload",
            "source": e.listing,
            "retrieved": retrieved,
            "version_rule": "version = install package release date (YYYY.MM.DD) as listed on whdload.de",
        },
        "game": {
            "title": e.title,
            "whdload": {"install_name": e.install_name},
            "ids": ids,
            "data": "user",
            "provenance": {
                "importer": "whdload",
                "source": e.listing,
                "retrieved": retrieved,
                "fields": imported_fields,
            },
        },
        "x-whdload-de": {
            "install_archive": e.archive,
            "install_archive_size": e.size,
            "released": e.date,
            "info_page": e.info,
        },
    }
    if e.authors:
        m["authors"] = e.authors
    return m


def run_import(a: argparse.Namespace) -> int:
    from ..manifest import validate_manifest

    root = Path(a.root)
    out = Path(a.out) if a.out else root / "packages" / "games" / "_imported"
    base = a.base_url.rstrip("/")
    fetcher = PoliteFetcher(Path(a.cache), delay=a.delay, offline=a.offline)
    retrieved = datetime.now(UTC).strftime("%Y-%m-%d")
    entries: list[InstallEntry] = []
    errors = 0
    pages: list[tuple[str, str]] = []
    try:
        if a.from_dir:
            for f in sorted(Path(a.from_dir).glob("*.html")):
                pages.append(
                    (f"{base}/games/{f.name}", f.read_text(encoding="utf-8", errors="replace"))
                )
        else:
            listing = a.pages or [
                p.split("/", 1)[1]
                for p in parse_download_page(
                    fetcher.get_bytes(f"{base}/download.html").decode("utf-8", errors="replace")
                )
            ]
            for page in listing:
                url = f"{base}/games/{page}"
                try:
                    pages.append((url, fetcher.get_bytes(url).decode("utf-8", errors="replace")))
                except FetchError as e:
                    print(f"error: {e}")
                    errors += 1
    except FetchError as e:
        print(f"error: {e}")
        return 1
    for url, text in pages:
        got = parse_listing(text, url)
        entries.extend(got)
        print(f"{url}: {len(got)} installs")
    by_name: dict[str, InstallEntry] = {}
    for e in entries:
        by_name.setdefault(package_name(e.install_name), e)
    out.mkdir(parents=True, exist_ok=True)
    invalid = 0
    for name, e in sorted(by_name.items()):
        m = game_manifest(e, retrieved)
        res = validate_manifest(m)
        if not res.ok:
            invalid += 1
            print(f"{name}: invalid: {res.errors[0]}")
            continue
        (out / f"{name}.json").write_text(
            json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(
        f"parsed {len(entries)} rows, {len(by_name)} unique installs, wrote {len(by_name) - invalid} manifests to {out}"
    )
    print(f"http requests: {fetcher.requests}, cache hits: {fetcher.cache_hits}")
    for name in a.fetch_installs or []:
        e = by_name.get(package_name(name))
        if e is None:
            print(f"{name}: not in the catalogue")
            errors += 1
            continue
        if not fetcher.allowed(e.archive):
            print(
                f"{name}: robots.txt disallows {e.archive}; not downloading (fetch it manually if the terms allow)"
            )
            errors += 1
            continue
        try:
            data = fetcher.get_bytes(e.archive)
            info = inspect_archive(data, e.archive.rsplit("/", 1)[-1])
        except (FetchError, ArchiveError) as ex:
            print(f"{name}: {ex}")
            errors += 1
            continue
        report = out / f"{package_name(name)}.install-inspection.json"
        report.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        print(
            f"{name}: {len(data)} bytes sha256 {hashlib.sha256(data).hexdigest()}; inspection in {report}"
        )
    return 1 if errors else 0
