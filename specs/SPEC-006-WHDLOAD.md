# SPEC-006 — WHDLoad and game packages

Status: **Normative, version 1** (draft until the first public release)
Applies to: `amiget_repo` (importers, catalogue), `amiget` client (search, matching, install)

## 1. Principles

1. Game metadata is searchable without any game data present.
2. The official repository distributes **no copyrighted commercial game data**,
   no Kickstart ROMs and no files whose redistribution terms are unknown.
3. WHDLoad installation archives ("installs", containing slaves, icons and
   install scripts) are referenced at their upstream location
   (`whdload.de`) and are mirrored only if their terms permit it.
4. Users supply game data: preinstalled archives, extracted installations, or
   (later) original media. These enter through source providers (SPEC-005).
5. Filename similarity is used for discovery only, never as proof of
   compatibility.
6. Saved games, high scores and user configuration are never removed by normal
   package removal.

## 2. Identity model

| Level | Example | Where modelled |
|---|---|---|
| Title | *Turrican II* | `game` object: `title`, `alt_titles`, `ids` |
| Edition | OCS English 1991 Rainbow Arts release; CD32 release | `game.editions[]` |
| Data set | The specific disk set of an edition that a slave supports | `game.editions[].datasets[]` |
| Installation release | WHDLoad slave/install release 1.3 by a given author | the **package release** (`version`) |
| Installed instance | Files under `Games:Turrican2/` | local state (SPEC-003) |

One package `game:<name>` represents one WHDLoad installation line for a title
(for titles with separate WHDLoad installs per edition, e.g. AGA and CD32, there
are separate packages `game:foo` and `game:foo-cd32`, linked via `ids.title`).
Package versions follow the WHDLoad install version (e.g. `1.3`).

## 3. The `game` object

```json
"game": {
  "title": "Turrican II",
  "alt_titles": ["Turrican 2: The Final Fight"],
  "year": 1991,
  "developer": "Factor 5",
  "publisher": "Rainbow Arts",
  "genres": ["action", "platform"],
  "languages": ["en"],
  "chipset": ["ocs"],
  "players": { "max": 1 },
  "controls": ["joystick"],
  "hardware": { "chip_ram_kib": 512, "fast_ram_kib": 0, "cpu_features": [] },
  "whdload": {
    "install_name": "Turrican2",
    "min_version": 10,
    "slaves": [ { "path": "Turrican2/Turrican2.slave", "version": 1.3,
                  "sha256": "…", "requires_version": 10 } ],
    "kickstart": [ ]
  },
  "ids": { "whdload": "Turrican2", "title": "turrican2" },
  "data": "user",
  "editions": [ … ],
  "provenance": { "importer": "whdload", "source": "https://www.whdload.de/games/Turrican2.html",
                  "retrieved": "2026-11-28" }
}
```

All fields except `title` and `data` are optional. **Unknown values are
omitted, never guessed.** Allowed values:

* `genres`: lowercase words from the controlled list in
  `schemas/game-genres.txt` (unknown genres are a lint warning).
* `languages`: ISO 639-1 codes.
* `chipset`: `ocs`, `ecs`, `aga`, `cd32`.
* `controls`: `joystick`, `mouse`, `keyboard`, `cd32pad`, `lightgun`.
* `data`: `user` (game data must be supplied by the user), `free` (the game
  itself is freely redistributable; the repository may host or reference it),
  `none` (the package is complete without game data, e.g. demos bundled with the
  install).
* `whdload.kickstart`: list of `{ "name": "kick40068.A1200", "sha256": [...] }`
  required by kickemu slaves; resolved through external components (§7).
* `ids`: external identifiers, keys `[a-z0-9_]+`, string values. Known keys:
  `whdload` (install name on whdload.de), `title` (amiget title grouping key),
  `hol` (Hall of Light), `lemon` (Lemon Amiga). Presence of an ID does not imply
  that metadata was copied from that database.

### 3.1 Editions and data sets

```json
"editions": [
  { "id": "ocs-en", "description": "Original release (2 disks)",
    "chipset": ["ocs"], "languages": ["en"],
    "datasets": [
      { "id": "v1", "description": "Rainbow Arts release",
        "fingerprints": [ { "path": "Turrican2/data/disk.1", "size": 901120, "sha256": "…" } ] }
    ] }
]
```

A data set fingerprint lists files *of an installed game* with sizes and
(legally publishable) digests. Digests of copyrighted files are facts, not the
files; publishing them is permitted. A data set is **verified** when every
listed fingerprint matches.

## 4. Package shape for preinstalled archives

```json
{
  "format": 1, "id": "game:turrican2", "kind": "game",
  "name": "Turrican II", "version": "1.3", "revision": 1,
  "summary": "Run-and-gun platformer (WHDLoad)",
  "categories": ["games/action"],
  "license": { "name": "WHDLoad install: freeware; game: commercial", "redistributable": false },
  "depends": ["whdload >= 10"],
  "sources": [
    { "id": "game", "kind": "user", "archive": "lha",
      "match": {
        "filename": ["Turrican2_v1.3*.lha", "Turrican2*.lha"],
        "contains": ["Turrican2/Turrican2.slave"],
        "slave": { "path": "Turrican2/Turrican2.slave", "sha256": ["…"] },
        "sha256": ["…known preinstalled archive digests…"]
      } }
  ],
  "install": [
    { "op": "copy_tree", "source": "game", "from": "Turrican2", "to": "${GAMESDIR}/Turrican2" }
  ],
  "game": { … }
}
```

`match` fields (all optional, at least one required):

| Field | Discovery or verification |
|---|---|
| `filename` | discovery: case-insensitive patterns (SPEC-001 §9.2 subset) |
| `contains` | structural: paths that must exist in the archive listing |
| `slave` | verification: the slave at `path` has one of the digests |
| `sha256` | verification: the whole archive has one of the digests |
| `dataset` | verification: an edition/data set id whose fingerprints must match |

## 5. Match levels

For each (package, user artifact) pair the client computes one of:

| Level | Meaning | May install? |
|---|---|---|
| `none` | Nothing matches | no |
| `candidate` | Filename pattern matches only | no (shown in search as "candidate local data") |
| `structural` | All `contains` paths present in the archive listing | yes, with explicit `--unverified` |
| `verified` | Archive digest, slave digest or data set fingerprints match | yes |
| `incompatible` | Structure matches but a verification digest list exists and nothing in it matches | no |

Verification digests are computed only when an artifact is selected for
installation (or on `amiget source verify`), never during searches.

## 6. Locally identified games

A preinstalled archive with no catalogue match may be installed with
`amiget install --archive <path>`:

* The client inspects the archive: it must contain exactly one top-level
  directory with at least one `*.slave` file (parsed per §8).
* A synthetic manifest is generated: ID `game:local-<dirname lowercased,
  non-alnum → "-">`, version from the slave (or `0`), origin repository `local`,
  verification status `unverified`, one `copy_tree` step into `${GAMESDIR}`.
* The synthetic manifest is stored with the installed record like any other
  manifest; the package is managed, upgradable only by another `--archive`
  install.

## 7. WHDLoad itself and Kickstarts

* WHDLoad is an ordinary package (`whdload`), installing `C:WHDLoad` and friends
  from the official distribution archive. An already installed WHDLoad is
  detected through the external package `whdload-external` (probe on
  `C:WHDLoad` `$VER`) which `provides: ["whdload = <detected>"]`.
  (Format 1 detection: the probe's detected version is the provided version.)
* Kickstart images are external components (`kind: "external"`, `rom` probes).
  The repository publishes names and digests only.
* `amiget doctor whdload` reports: WHDLoad presence and version, `GAMESDIR`
  configuration, Kickstart directory and recognized images, CPU/chipset/memory
  profile, and installed games whose slaves require a newer WHDLoad or missing
  Kickstarts.

## 8. Slave format (informative, used by tools and client)

A WHDLoad slave is an AmigaDOS hunk executable whose first code hunk begins with
the `WHDLoadSlave` structure (offsets relative to the start of the code hunk
data, values big-endian):

| Off | Type | Field |
|---|---|---|
| 0 | u8[4] | security code (`moveq #-1,d0; rts` = `70 FF 4E 75`) |
| 4 | u8[8] | `WHDLOADS` |
| 12 | u16 | ws_Version (required WHDLoad version) |
| 14 | u16 | ws_Flags |
| 16 | u32 | ws_BaseMemSize |
| 20 | u32 | ws_ExecInstall |
| 24 | u16 | ws_GameLoader (rel. offset) |
| 26 | u16 | ws_CurrentDir (rel. offset to C string, 0 = none) |
| 28 | u16 | ws_DontCache |
| 30 | u8 | ws_keydebug (version ≥ 4) |
| 31 | u8 | ws_keyexit (version ≥ 4) |
| 32 | u32 | ws_ExpMem (version ≥ 8; signed — negative means optional) |
| 36 | u16 | ws_name (version ≥ 10, rel. offset to C string) |
| 38 | u16 | ws_copy (version ≥ 10) |
| 40 | u16 | ws_info (version ≥ 10) |
| 42 | u16 | ws_kickname (version ≥ 16) |
| 44 | u32 | ws_kicksize (version ≥ 16) |
| 48 | u16 | ws_kickcrc (version ≥ 16) |
| 50 | u16 | ws_config (version ≥ 17) |

Flag bits relevant to compatibility, as recalled from the public `whdload.i`
developer include: `WHDLB_Req68020` = bit 4 (`$0010`), `WHDLB_ReqAGA` = bit 5
(`$0020`). **See DECISIONS D-016**: these values must be re-verified against the
current `whdload.i` before they drive hard compatibility decisions; until then
tools record the raw `ws_Flags` value and report derived requirements as
*advisory*. String fields are read as Latin-1, terminated by
NUL, bounded by the hunk size; out-of-range offsets make the field unknown.

## 9. Installed instances and user data

* A game installation's files are resources owned by the game package
  (SPEC-003). Files created later by the game or WHDLoad (saves, high scores,
  `*.whdl_*` state files) are not owned and therefore never deleted.
* Files that were shipped by the package but modified since installation
  (e.g. a high-score table shipped in the archive) are *user-modified* and are
  preserved on removal and upgrade.
* The installation directory is removed on package removal only when it is empty
  after removing unmodified owned files.
* ToolTypes in the game icon: the icon file is an ordinary owned file; if the user
  edits ToolTypes the icon becomes user-modified and is preserved. (Structured
  ToolType merging is planned, SPEC-001 reserved op `set_tooltype`.)

## 10. Slave-only upgrades

A new package release whose `game.whdload.slaves` declare compatibility with the
installed data set (`datasets` ids listed in the slave entry `datasets`) may be
installed as an ordinary upgrade: the transaction replaces only the changed
files (the slave, possibly icon/readme). If the new release does not declare the
installed data set compatible, the upgrade is refused with
`ADDITIONAL_DATA_REQUIRED` and the user must supply a matching source.

## 11. Importer requirements (tools)

* The whdload.de importer reads the public install listings, records
  `provenance` for every imported field, and stores imported metadata in
  `packages/games/_imported/` separately from manual corrections in
  `packages/games/<name>.json` overlays. A refresh overwrites only imported files;
  overlays win field by field: objects merge recursively, any other overlay
  value (including arrays) replaces the imported one, and `null` deletes the
  field (D-027).
* whdload.de listings carry no install version: imported manifests use the
  install package release date as `version` (`YYYY.MM.DD`) unless an overlay
  sets one, are `quality: "discovered"`, and carry no sources or install steps
  until an install archive has been fetched and verified (D-027).
* The importer fetches politely (single connection, delay between requests,
  identifying but generic User-Agent, honours `robots.txt`) and caches responses.
* Install archives are downloaded only when explicitly requested, inspected
  (slave parsing, file list), and referenced by URL + SHA-256; not mirrored
  unless their terms are confirmed.
* Third-party databases (Hall of Light, Lemon Amiga, Amiberry's whdboot data)
  are not scraped or redistributed until their terms are evaluated
  (`docs/data-sources.md`).

## 12. Search states

Client game search output distinguishes, per package: `installed`,
`available-locally` (verified or structural match in a registered source),
`candidate` (filename-only match), `needs-data` (no local data), `incompatible`
(hardware summary excludes this machine), `needs-deps` (required external
components missing, e.g. a Kickstart image).
