# External data sources — terms evaluation status

Status as of 2026-11-28. "Evaluated" means a human has read and recorded the
source's terms of use and, where needed, obtained permission. **None of the sources
below is fully evaluated yet**; nothing imported from them is published by the
official repository. Imported data stays in gitignored directories (`imports/`) or
in `packages/` as `draft`/`discovered` entries that the build excludes by default.

| Source | What we use | robots.txt (checked 2026-11-28) | Terms status | Published? |
|---|---|---|---|---|
| whdload.de | install listing pages (`games/<range>.html`) | present; disallows `/cgi-bin/`, `/whdload/`, `/originals/`, `/pic/`, `/{apps,ctros,demos,games,mags}/all.html`, `/guestbook.html`, `/*.lha$`, `/mantis/` | not evaluated; permission from the WHDLoad maintainers should be sought before publishing imported metadata | no |
| Aminet (aminet.net) | `RECENT`/`INDEX` text lists, `<dir>/<name>.readme`, selected archives | none (`/robots.txt` returns 404) | site terms not evaluated; each archive has its own distribution terms (`Distribution:` header, often missing) | no (two drafts in `packages/`, excluded from builds) |
| Hall of Light (hol.abime.net) | only HOL ID numbers as printed on whdload.de listings | not accessed | not evaluated; not scraped | no |
| Lemon Amiga | only Lemon IDs as printed on whdload.de listings | not accessed | not evaluated; not scraped | no |
| Amiberry WHDLoad data (`whdboot`, `whdload_db.xml`) | nothing | not accessed | not evaluated (licence and provenance of the database unknown to us) | no |

## whdload.de

Structure found: `download.html` links 75 game listing pages (`games/1-9.html`,
`games/A0-Ak.html`, …, `games/Z.html`; it states "Games (2719)"). Each listing row
gives the install archive link (`<Name>.lha`, link text = title), an info page
(`<Name>.html`), archive size in bytes, release date, download counter, author(s),
Hall of Light ID and Lemon Amiga ID. Info pages contain the install readme.

Importer behaviour (`amiget-repo import-whdload`): fetches `robots.txt`,
`download.html` and the listing pages only, sequentially with ≥ 1 s delay (default
1.5 s), User-Agent `amiget-repo/0.1.0 (+https://amiget.org)`, responses cached under
`.cache/http/`. The download counter is deliberately not imported (volatile).
`--fetch-installs` checks robots.txt first and therefore refuses whdload.de archives.

Real run on 2026-11-28: 77 requests, 75 listing pages, 2850 table rows (some installs
are listed under several titles), **2719 unique installs**, 2719 valid `discovered`
manifests written to the gitignored `imports/whdload/_imported/`.

## Aminet

Formats found: `RECENT` and `INDEX` are plain text, one line per archive:
`name  dir  size  age  description` (header lines start with `|`); `INDEX` is the full
list (≈ 7 MB). Readmes are `<dir>/<stem>.readme` with `Key: value` headers (`Short`,
`Author`, `Uploader`, `Type`, `Version`, `Replaces`, `Architecture`, `Requires`,
`Distribution`, `URL`, `Kurz`, …) followed by a blank line and free text. Many readmes
lack `Version:` and/or `Distribution:`.

Importer behaviour (`amiget-repo import-aminet`): parses readmes and index lists,
writes `quality: "draft"` manifests with provenance, never install steps (suggestions
go to `x-amiget-import`), and downloads archives only with `--download`.

Real run on 2026-11-28 (with `--download`): `util/libs/ReqToolsUsr.lha` (171 301 bytes,
66 entries, `-lh5-`/`-lh0-`, level-0 headers, all CRCs valid; readme has no `Version:`)
and `util/arc/lha.run` (173 803 bytes, Amiga LhA 2.15 self-extracting: hunk stub with an
embedded LHA archive, 6 members, Amiga protection bits present). Curated drafts are in
`packages/commands/lha/` and `packages/libraries/reqtools/`.

## Policy until evaluation is complete

* Metadata imported from these sources is not published.
* No archives are mirrored; manifests reference upstream URLs with SHA-256.
* No game data or Kickstart ROMs, ever (see `SECURITY.md`).
