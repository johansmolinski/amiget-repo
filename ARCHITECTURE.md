# Architecture of amiget-repo

## Role

`amiget-repo` is the **producer** of every format the amiget C client consumes:
package manifests (SPEC-001), the static repository with its `release`, signatures
and AGIX catalogue (SPEC-002), and game metadata (SPEC-006). Byte-level fidelity to
those specs is the overriding design goal; where the specs were ambiguous the chosen
reading is recorded in `DECISIONS.md` (D-019 onwards) and in the spec text.

## Data flow

```
packages/**/*.json ─┐                         ┌─> snapshots/<seq>/packages/…/<e>-<v>-<r>.json (canonical JSON)
games/_imported +   ├─ load (strict JSON,     │
games overlays ─────┘   overlay merge)        ├─> snapshots/<seq>/index.agix  (AGIX 1.0, deterministic)
        │                                     │
        ▼                                     ├─> release  (sequence, index size + sha256, created)
  schema (jsonschema 2020-12)                 │
  semantic validation (manifest.py)           └─> release.sig (Ed25519, only with --sign-with / sign)
  quality filter, duplicate/equal versions
  dependency resolvability (warnings)
  source verification (cache + mirror dirs)
  immutability vs previous snapshot, case-insensitive path collisions
```

Chain of trust: `release` (signed) → `index-sha256` → AGIX `VERS` manifest digests →
manifest `sha256` of each source.

## Modules (`src/amiget_repo/`)

| Module | Responsibility |
|---|---|
| `version.py` | SPEC-001 §3 parsing/comparison (parts PRE < END < ALPHA < NUM, arbitrary-length numbers without integer conversion) |
| `deps.py` | §4.2 dependency/provide grammar, canonical formatting, §4.3 constraint matching |
| `conditions.py` | §5 validation (depth ≤ 8), three-valued evaluation against a `SystemProfile`, SPEC-002 §6.7 compatibility summary |
| `paths.py` | §9.1 destination/source path grammar, §9.2 pattern subset |
| `canonjson.py` | strict JSON (duplicate keys, depth 32, 1 MiB, BOM, NaN, lone surrogates) and canonical serialisation |
| `manifest.py` | schema + semantic validation (`Issue` lists with JSON-pointer paths), `Manifest` accessors |
| `agix.py` | AGIX writer, independent byte-level reader, validator (client checks + strict tool checks with error codes), Appendix A dump |
| `release.py` | release manifest, `release.sig`, key IDs, key files, rollback/equivocation check, rotation statements |
| `build.py` | the pipeline above; `BuildOptions`/`BuildResult` |
| `publish.py` | `verify_repository`, `publish` (append-only copy, atomic release swap), `serve` |
| `archive/lzh.py` | LZH static-Huffman decoder (-lh5-/-lh6-/-lh7-) and an honest -lh5- encoder |
| `archive/lha.py` | LHA headers levels 0/1/2 (extended headers, Amiga comments/protection, SFX stubs), CRC-16, writer |
| `archive/hunk.py` | hunk walker (first HUNK_CODE), WHDLoad slave parser (SPEC-006 §8), `$VER:` scan, synthetic hunk/slave builders |
| `archive/inspect.py` | archive inspection JSON, path safety classification, bounded `safe_extract` |
| `importers/http.py` | polite fetcher: robots.txt with `*`/`$`, ≥ 1 s delay, single sequential connection, on-disk cache |
| `importers/aminet.py`, `importers/whdload.py` | importers producing drafts / discovered metadata |
| `testrepo.py` | deterministic synthetic e2e repository |
| `vectors.py` | shared vector generation (self-checking against RFC 8032 / NIST values) |
| `cli.py` | argparse front end |

## Key invariants

* **Determinism.** AGIX output depends only on manifests and META; manifests are
  serialised canonically; file walks are sorted; timestamps come from `--created`
  or `SOURCE_DATE_EPOCH`. Tests build twice (and from a regenerated test repo) and
  compare every byte.
* **Writer/reader separation.** The AGIX reader decodes every field from bytes with
  explicit `struct` formats; every build re-validates its own index in strict mode.
* **Immutability.** A snapshot directory is written to a temporary name and renamed;
  an existing snapshot is never rewritten; a changed release without a new revision
  fails the build; `publish` refuses to overwrite differing files.
* **Untrusted input.** Archives, web pages and imported metadata are data. Archives
  are parsed in memory with size/entry limits; paths are classified (absolute,
  `vol:`, `..`, AmigaDOS `//`); extraction happens only into an empty caller-chosen
  directory. Importers never mark anything installable.
* **No guessing in game metadata.** Unknown values are omitted (`NONE`/0 in AGIX).

## Validation layers for AGIX

`validate_agix(data, strict=False)` implements SPEC-002 §6.11 (what a client must
check). `strict=True` (default for tools) adds: STRS ordering/UTF-8/boundaries,
META ordering and required keys, version ordering newest first, contiguous DEPS/PROV
ranges with back-references, DEPS clause/alt ordering, VIDX ordering and one-to-one
coverage of PROV, GAME/PKGS back-references, SRCH order, reserved fields zero. Error
codes (`MAGIC`, `SECTION_OVERLAP`, `STRREF`, `PKGS_ORDER`, `VERS_RANGE`, …) are used
by the malformed vectors' README.

## Tests

`tests/` (pytest): version/deps vectors in both directions, conditions, schema and
semantic validation, AGIX round trip / sample vector reproduction / malformed vectors,
release signing incl. tampering, rollback and rotation, LHA codec and headers
(cross-checked with `/usr/bin/lha` and archives created by `jlha`), hunk/slave parsing,
inspection, build determinism/immutability/publication, importers on synthetic fixtures,
CLI end to end (including `serve` in a subprocess).
