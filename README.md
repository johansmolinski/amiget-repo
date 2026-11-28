# amiget-repo

Repository tooling for **amiget**, a package manager for classic AmigaOS
(68k, AmigaOS 1.3–3.2). This repository holds the normative package/repository
specifications, the JSON Schema, shared cross-language test vectors, package
definitions and the Python tools that turn definitions into a signed, static
repository consumed by the C client (`amiget-client`, developed separately).

* Specs: [`specs/SPEC-001-PACKAGE.md`](specs/SPEC-001-PACKAGE.md),
  [`specs/SPEC-002-REPOSITORY.md`](specs/SPEC-002-REPOSITORY.md),
  [`specs/SPEC-006-WHDLOAD.md`](specs/SPEC-006-WHDLOAD.md); decisions in
  [`DECISIONS.md`](DECISIONS.md).
* Schema: [`schemas/package-manifest-1.schema.json`](schemas/package-manifest-1.schema.json)
  (JSON Schema 2020-12) plus semantic validation in `amiget_repo.manifest`.
* Shared vectors: [`specs/vectors/`](specs/vectors/) (versions, dependency strings,
  crypto, AGIX sample/dump/malformed, signed release).
* Status, test results and gaps: [`ROADMAP.md`](ROADMAP.md). Design: [`ARCHITECTURE.md`](ARCHITECTURE.md).
  Keys, untrusted input and copyright policy: [`SECURITY.md`](SECURITY.md).

The public website is in the sibling repository `web` (amiget-web).

## Setup

Requires Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync                 # creates .venv with runtime + dev dependencies (from uv.lock)
uv run pytest           # full test suite
uv run amiget-repo --help
```

Runtime dependencies: `jsonschema`, `cryptography`. Everything else is stdlib,
including the LHA reader/writer.

## Commands

| Command | Purpose |
|---|---|
| `init` | create `amiget-repo.json` (repository identity) and the directory skeleton |
| `validate [PATH…]` | JSON Schema + semantic validation (default: `packages/`) |
| `lint [--strict]` | validation plus warnings (unknown genres, missing `quality`, …) |
| `build --out DIR` | definitions → validation → dependency check → [source verification] → AGIX → immutable snapshot → `release` [→ signature] |
| `keygen` | Ed25519 key; private key to `~/.config/amiget-repo/keys/<name>.key` (0600), prints `ed25519:<hex>` |
| `sign DIR --key KEY` | write `release.sig` and `keys/<keyid>.pub` (explicit production signing step) |
| `verify DIR --key ed25519:…` | signature, sequence, index size/digest, AGIX validation, every manifest digest |
| `publish SRC DEST` | copy a verified build into a static publication directory (never overwrites published snapshots; release/sig replaced last) |
| `serve DIR` | static HTTP server, default `127.0.0.1:8080` |
| `agix-dump INDEX` | validate an index and print the canonical text dump (SPEC-002 Appendix A) |
| `inspect-archive FILE` | LHA/ZIP inspection as JSON (entries, tree, readmes, installer scripts, executables, libraries, WHDLoad slaves, `$VER:` strings, digests) |
| `import-aminet` | Aminet readme/index → draft manifests (`--download` to add size/sha256 and inspection) |
| `import-whdload` | whdload.de install catalogue → `game:` metadata in `packages/games/_imported/` |
| `gen-vectors` | regenerate `specs/vectors/` (crypto, AGIX, release) |
| `testrepo` | generate the synthetic end-to-end test repository |

`amiget-repo <command> --help` documents every option.

## Repository source layout

```
amiget-repo.json            repository identity and directories
packages/**/<name>-<version>.json   one manifest per release (any sub-directory)
packages/games/_imported/   importer output (never edited by hand)
packages/games/<name>.json  manual overlays for imported games (win field by field)
artifacts/<aa>/<sha256>     redistributable artifacts for `repo` sources
```

Only releases with `quality` `tested` or `published` are built unless
`--include-drafts` is given. The definitions currently in `packages/` are
**drafts** (LhA 2.15 and ReqTools 2.9a from Aminet, with real digests of the
archives downloaded on 2026-11-28) and are therefore not published by default.

## Build output (static repository)

```
<out>/
├── release                      signed text manifest (SPEC-002 §3)
├── release.sig                  amiget-signature: 1 (only after signing)
├── keys/<keyid>.pub             informational public keys
├── artifacts/<aa>/<sha256>      copied `repo` artifacts
└── snapshots/<8-digit seq>/
    ├── index.agix
    └── packages/<pkg|game>/<name>/<epoch>-<upstream>-<revision>.json   canonical JSON
```

Builds are deterministic: identical definitions, sequence and `--created` (or
`SOURCE_DATE_EPOCH`) give identical bytes. A new build into the same `--out`
creates the next snapshot and fails if a previously published release changed
without a new revision.

## End-to-end test repository (for the C client)

```sh
# 1. synthetic upstream archives, user archives and package definitions
uv run amiget-repo testrepo --out /tmp/amiget-e2e --base-url http://127.0.0.1:8080

# 2. dev signing key (private key stays outside the served tree)
uv run amiget-repo keygen --name e2e --public-out /tmp/amiget-e2e-trusted.key
#    -> private: ~/.config/amiget-repo/keys/e2e.key, public printed as ed25519:<hex>

# 3. build + sign (url sources verified against the generated upstream files)
uv run amiget-repo --root /tmp/amiget-e2e build --out /tmp/amiget-e2e/repo \
    --created 2026-11-28T12:00:00Z --verify-sources --mirror-dir /tmp/amiget-e2e/upstream \
    --sign-with ~/.config/amiget-repo/keys/e2e.key
uv run amiget-repo verify /tmp/amiget-e2e/repo --key-file /tmp/amiget-e2e-trusted.key

# 4. serve: repository base URL is http://127.0.0.1:8080/repo/
uv run amiget-repo serve /tmp/amiget-e2e --port 8080
```

The client then uses `amiget repo add test http://127.0.0.1:8080/repo/ --key ed25519:<hex>`
(identity `org.amiget.test`). User-supplied game archives are in
`/tmp/amiget-e2e/user-archives/` (`TestGame_v1.0_0001.lha`, `TestGame_v1.1_0001.lha`);
`TESTREPO.txt` lists every generated file with its SHA-256. Package IDs:
`hellolib` (1.0, 1.1), `hello-tool` (1.2, 1.3), `shared-a`, `shared-b`, `clash-tool`,
`declared-conflict`, `tcp-a`, `tcp-b`, `netapp`, `net-external`, `meta-hello`,
`cycle-a`, `cycle-b`, `variant-tool`, `whdload` (synthetic stand-in, 18.9),
`game:testgame` (1.0, 1.1), `artifact-tool`.

## Licence

Copyright (C) 2026 Johan Smolinski.

| Part | Licence |
|---|---|
| Python tooling (`src/`, `tests/`, `tools/`) | GPL-3.0-or-later ([LICENSE](LICENSE)) |
| `specs/` (SPEC-001/002/006) | CC BY 4.0 ([specs/LICENSE](specs/LICENSE)) |
| `specs/vectors/`, `schemas/` | CC0-1.0 — reusable by any implementation |
| Synthetic test repository and fixtures | CC0-1.0 |

The code licence does not cover package metadata or catalogue data imported from
third-party sources (Aminet, whdload.de); those follow their sources' terms
(see `docs/data-sources.md`). See DECISIONS.md D-031.
