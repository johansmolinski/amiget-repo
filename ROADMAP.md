# Roadmap and status

Status as of 2026-11-28. "Implemented" means implemented **and** covered by tests in
`tests/`; nothing here has been exercised against the real C client yet (it is being
written in parallel).

## Test results

`uv run pytest`: **351 passed** in ~8 s (Python 3.13.5, Linux). `uv run mypy` (strict):
no issues in 24 source files. `uv run ruff check`: clean.

| File | Tests | Covers |
|---|---:|---|
| test_version.py | 68 | every line of `specs/vectors/versions.txt` in both directions, invalid versions |
| test_deps.py | 48 | all 35 lines of `specs/vectors/deps.txt`, provides, §4.3 matching |
| test_conditions.py | 45 | validation, depth limit, references, three-valued evaluation, §6.7 summary |
| test_manifest.py | 57 | strict JSON, schema, semantic rules (paths, ops, when rule, options, variants, sources, game object) |
| test_agix.py | 24 | round trip, sample vector + dump reproduction, all 10 malformed vectors, determinism, layout |
| test_release.py | 26 | release/sig parsing and rejection cases, tampering, key files, rollback/equivocation, rotation, release vectors |
| test_lha.py | 33 | lh5 codec, header levels 0/1/2 × lh0/lh5, CRCs, corruption, limits, SFX stubs, `/usr/bin/lha` extraction of our archives, reading `jlha`-created archives |
| test_inspect.py | 15 | hunk walker, slave parser, inspection JSON (LHA/ZIP), unsafe paths, safe extraction |
| test_build.py | 14 | test repository end to end (build + sign + verify), determinism (twice + regenerated input), immutability, duplicates, equal versions, quality filter, dependency check, source verification, overlays, publication |
| test_importers.py | 12 | Aminet readme/index/drafts, whdload.de listing/download page/manifests/offline import, robots.txt rules, fetcher policy |
| test_cli.py | 9 | every command's `--help`, full CLI workflow, `agix-dump` byte equality, `gen-vectors` reproducibility, `serve` subprocess |

## Cross-language results (with amiget-client)

* The C client's canonical AGIX dump of `specs/vectors/agix/sample.agix` is byte-identical
  to `amiget-repo agix-dump`; all `malformed/` vectors are rejected by the C validator.
* Version vectors: identical results in Python, native C and the m68k build (vamos).
* All shared sample manifests are accepted by the C manifest parser.
* End-to-end: repository built and signed by these tools, served over HTTP and consumed
  by the client (`amiget-client/tests/integration/e2e.sh`, 85 checks passing).

## Implemented

* SPEC-001: version parsing/comparison, dependency grammar and canonical form,
  condition language (validation, evaluation, summary), JSON Schema 2020-12 and
  semantic validation of manifests including SPEC-006 §3 game objects.
* SPEC-002: AGIX 1.0 writer (all sections), independent reader, client-level and strict
  validation with error codes, canonical dump; release manifest, `release.sig`, key IDs,
  Ed25519 sign/verify, key files, rotation statements, rollback/equivocation logic.
* Build pipeline with immutability, case-collision, duplicate and equal-version checks,
  quality filter, dependency resolvability warnings (`--strict-deps` for errors), source
  verification with content-addressed cache and mirror directories, deterministic output,
  optional signing; `verify`, `publish` (append-only), `serve` (loopback by default).
* Pure-Python LHA reader (levels 0/1/2, -lh0-/-lh5-/-lh6-/-lh7-/-lhd-, CRC-16, Amiga
  comments and protection, self-extracting stubs) and writer (-lh0-/-lh5-, levels 0/1/2).
  ZIP via `zipfile`. Archive inspection JSON incl. WHDLoad slave parsing and `$VER:`.
* Importers: Aminet (readme/index parsing, drafts, `--download`) and whdload.de
  (catalogue listing, polite fetching, overlays). Real runs: 2719 WHDLoad installs
  parsed; two Aminet archives downloaded and inspected (see `docs/data-sources.md`).
* Shared vectors: `crypto.txt`, `agix/sample.agix` + dump + 10 malformed indexes,
  signed release + tampered copy + rotation statement.
* Synthetic end-to-end test repository generator (`testrepo`).

## Partial

* **Package definitions:** only two drafts (LhA 2.15, ReqTools 2.9a) with real digests;
  install steps written from inspection, untested on hardware. Nothing is `tested`.
* **Dependency validation** checks that each `depends`/`recommends` clause is satisfiable
  by *some* release or provide; it does not run a full resolver (cycles are allowed, as
  in the test repository).
* **Condition evaluation** against a system profile exists for tooling; there is no
  hardware-profile import yet.
* **WHDLoad slave flags:** raw `ws_Flags` recorded, `Req68020`/`ReqAGA` reported as
  advisory only (D-016 still open: bit values not verified against a current `whdload.i`).
* **Aminet requirement guessing** is heuristic and only produces suggestions in
  `x-amiget-import`.

## Planned

* Real, `tested` packages (WHDLoad, common libraries, TCP/IP externals, Kickstart
  external components with ROM digests).
* Full dependency resolver simulation in `lint` (conflicts, alternatives, cycles report).
* `inspect-archive` support for LZX/DMS (currently unsupported, reported as such).
* Automatic key-rotation publication helper (`keys/rotation-*` generation is available
  as a library function, not yet as a CLI command).
* Hosting/publication automation (no DNS or production infrastructure is touched by these
  tools).
* The public website lives in the separate `web` repository (amiget-web); keep its feature
  claims in line with the client ROADMAP status.

## Blockers / open questions

* **Data source terms:** whdload.de, Aminet, HOL, Lemon Amiga and Amiberry terms are not
  evaluated; imported metadata cannot be published until they are (`docs/data-sources.md`).
  whdload.de's robots.txt disallows `*.lha`, so install archive digests cannot be obtained
  automatically; a permission/mirror arrangement is needed for real `game:` packages.
* ~~Copying an archive root~~ — resolved by D-029 (`from: "."` for `copy_tree`/`copy_glob`,
  implemented in the tools and the client).
* ~~Self-extracting LHA~~ — resolved by D-030: `archive: "lha"` means a plain LHA archive
  (first header at offset 0). The client rejects self-extracting files explicitly; such
  upstream artifacts need a repository-hosted plain archive (if redistributable) or a
  future `archive: "lha-sfx"` type.
* D-016 (slave flag bits) remains unverified.
* ~~Licence~~ — resolved by D-031: GPL-3.0-or-later code, CC BY 4.0 specs, CC0 vectors/schemas.
