# Contributing

## Development setup

```sh
uv sync
uv run pytest            # must pass
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy              # strict; type annotations are required everywhere
```

## Changing a format

The specs in `specs/` are normative and implemented independently in C. Any change
that affects bytes on the wire or accepted input:

1. edit the spec text minimally;
2. append a decision to `DECISIONS.md` (next free `D-NNN`) stating the problem, the
   decision and the alternatives;
3. update `schemas/` and the shared vectors (`uv run amiget-repo gen-vectors`), and
   tell the client maintainers (vectors are copied by
   `amiget-client/tools/sync-shared-fixtures.sh`);
4. never edit generated vectors by hand; `versions.txt` and `deps.txt` are hand-written
   and authoritative.

## Adding a package

* One JSON file per release under `packages/<area>/<name>/<name>-<version>.json`.
* Start with `quality: "draft"`; raise to `tested` only after installing it on real
  hardware or an emulator. Only `tested`/`published` releases are built by default.
* Reference upstream archives by URL with exact `size` and `sha256`
  (`uv run amiget-repo build --dry-run --verify-sources` checks them).
* Run `uv run amiget-repo lint` and fix warnings where possible.
* Published releases are immutable: change the `revision` for any modification.
* Use `amiget-repo inspect-archive` to see archive contents, executables, libraries,
  slaves and `$VER:` strings before writing install steps.

## Games

Imported metadata lives in `packages/games/_imported/` and is overwritten by the
importer; put corrections in `packages/games/<name>.json` overlays. Never add game
data, Kickstart ROMs or files with unknown redistribution terms (see `SECURITY.md`).
Unknown metadata is omitted, never guessed.

## Licensing of contributions

Contributions are accepted under the licence of the file being changed
(GPL-3.0-or-later for code, CC BY 4.0 for specs, CC0 for test vectors and
fixtures). New source files start with `SPDX-License-Identifier: GPL-3.0-or-later`.
