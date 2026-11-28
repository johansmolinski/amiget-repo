# Architectural decisions — formats and repository tools

Decisions that affect the package format, repository format and server tools.
Client-internal decisions are recorded in `amiget-client/DECISIONS.md` (numbered
`C-…`). Each entry states the decision, the alternatives considered and why.
Superseded decisions are kept and marked.

## D-001 — Two repositories instead of one monorepo

The original assignment proposed a monorepo. The project owner created two
repositories: `amiget-client` (C client, local state/transaction specs, emulator
integration) and `amiget-repo` (this one: Python repository tools, package
definitions, package/repository/WHDLoad specs, schemas, shared test vectors).
A future `web` repository will hold the public website (out of scope for now).

*Consequences:* shared test vectors live here under `specs/vectors/` and are
copied into the client by `amiget-client/tools/sync-shared-fixtures.sh`; the
client's CTest suite checks that its copy is identical when this repository is
checked out beside it (`../repo`). Specs SPEC-001/002/006 live here, SPEC-003/004/005
in the client repository.

## D-002 — Manifests are JSON, everywhere

Package definitions, snapshot manifests and local manifests all use JSON.
*Alternatives:* TOML/YAML for authoring (nicer to write) compiled to JSON for
clients. Rejected for format 1: the client must also parse local manifests
(`--manifest`), and maintaining two syntaxes doubles validation surface. JSON
Schema is the validation language required by the assignment. A small,
bounded-depth JSON parser is cheap in C.

## D-003 — Closed namespace set with `:` separator, `@` for repositories

`game:turrican2`, `api:bsdsocket`, `mui@official`. A colon looks like an AmigaDOS
device, so the CLI never interprets positional arguments as paths: local files
require explicit options. Package names are lowercase ASCII, so a package ID can
never be confused with a mixed-case volume path in our own output or state files.

## D-004 — Packaging revision separated with `_`, not `-`

Debian writes `upstream-revision`. Amiga upstream versions contain hyphens
(`1.0-beta2`), so the full version form is `[epoch:]upstream[_revision]` and
`_`/`:` are excluded from upstream versions. In manifests, `version`,
`revision` and `epoch` are separate fields; the textual form is only used in
dependency constraints and display.

## D-005 — Own version comparison algorithm (Debian-inspired)

Debian's algorithm sorts `1.0-beta2` *after* `1.0`, which is wrong for Amiga
upstream versions, and requires packagers to rewrite versions with `~`. amiget
tokenises into numeric runs, letter runs and `~`, recognises the prerelease
words `dev < alpha < beta < pre < rc`, and orders `PRE < END < ALPHA < NUM`.
Single letters are *not* prereleases because `1.0a` conventionally follows
`1.0` on the Amiga. Numeric runs compare numerically (`5.10 > 5.9`,
`40.68 > 40.9`, matching `$VER` conventions) which makes `2.04 = 2.4`; repositories
must not contain two versions that compare equal. Arbitrary-length digit runs
are compared without integer conversion, so no overflow is possible.

## D-006 — A constraint without a revision ignores revisions

`<= 1.0` matches `1.0_9`. Debian's behaviour (where `1.0` < `1.0-1`) is a
well-known trap; amiget avoids it.

## D-007 — Variants: first match in declaration order

Deterministic and easy to explain. Packagers list the most specific variant
first. `--variant` overrides only among compatible variants.

## D-008 — CPU modelled as model set + feature flags

Requirement from the assignment: no linear CPU hierarchy. The 68060 lacks
hardware 64-bit multiply and MOVEP, the 040/060 lack 6888x transcendental
instructions, EC/LC parts lack MMU/FPU. Packages require features
(`isa020`, `fpu`, `fpu-6888x`, `mmu`, `mul64`, `movep`) or list explicit models.

## D-009 — Single signed `release` file, everything else hash-bound

Only `release` is signed (Ed25519). Index, manifests and artifacts are bound by
SHA-256 digests along the chain. This keeps signature verification to one
operation per update (Ed25519 verification on a 7 MHz 68000 is slow — measured
figures are tracked in the client ROADMAP once available).

## D-010 — Monocypher (client) and `cryptography` (server) for Ed25519

Monocypher 4.0.2 is a small, portable C99 library, audited (Cure53, 2017) and
dual-licensed CC0/BSD-2-Clause. Its optional `monocypher-ed25519` module
implements RFC 8032 Ed25519 with SHA-512. The server uses `cryptography`
(OpenSSL). SHA-256 is implemented in the client from FIPS 180-4 and verified
against NIST vectors (it is a hash function, not a construction of our own).

## D-011 — AGIX uses 32-bit offsets and fixed-size records with string references

Fixed-size `PKGS`/`VERS`/`DEPS` records allow O(log n) lookup with constant
memory; variable-length data lives in a deduplicated string table. 32-bit offsets
limit an index to 4 GiB, far beyond foreseeable needs (100 000 packages ≈ tens of
MiB). Records may grow in minor versions; readers ignore trailing bytes.

## D-012 — Compatibility summary in version records is advisory

The full `requires` condition language cannot be encoded in fixed fields. The
index carries an exact summary for simple conjunctions and a *complex* flag
otherwise. Installation always evaluates the manifest.

## D-013 — Search via a dedicated case-folded `SRCH` section

Streaming one contiguous section is far faster on floppy/IDE than chasing string
references per package. An inverted index may be added later as another
optional section.

## D-014 — Rollback protection by sequence numbers; clock is untrusted by default

Many Amigas have no battery-backed clock. Sequence numbers prevent rollback;
`valid-until` is enforced only when the clock looks plausible. Freeze and
first-contact replay attacks are documented, not solved.

## D-015 — Key rotation statements signed by trusted keys

Rotation is specified now so that keys can be replaced without a client update.
The reference client implements explicit application first; automatic
application requires the multi-signature rule in SPEC-002 §4.3.

## D-016 — WHDLoad slave flag bits are advisory until verified

Slave structure offsets and `WHDLB_Req68020`/`WHDLB_ReqAGA` bits are written from
knowledge of the public `whdload.i` include, not from a verified copy in this
repository. Until verified, tools record raw values and treat derived CPU/AGA
requirements as advisory metadata, never as hard installation blockers.

## D-017 — Game identity: one package per WHDLoad installation line

Title, edition and data set are modelled inside the `game` object of the package
rather than as separate catalogue entities, to keep AGIX simple. Titles with
multiple WHDLoad installs (AGA/CD32) become several packages sharing
`ids.title`.

## D-018 — Imported metadata separated from manual overlays

Importers write to `packages/games/_imported/`; maintainers write overlays.
Refreshes never overwrite human corrections.

## D-019 — Variable references are recognised before the path segment grammar

SPEC-001 §9.1 forbids `:` in segments but also allows `${OPT:<name>}` inside
segments, which contains a colon. *Decision:* variable references (`${…}`) are
recognised first and the segment grammar applies to the text after substitution
(as §9.1 already required for the result). `${OPT:<name>}` must name a declared
`enum` or `string` option; `bool` options cannot be substituted into paths (their
textual form was never defined). Tools additionally check that every `enum` value
used in a path is a valid segment. *Alternative:* a different delimiter for
option variables (rejected: needless format change). Spec: SPEC-001 §9.1.

## D-020 — Options always have a default; `x-` keys in `options` are extensions

SPEC-001 §6 showed defaults in the example but did not require them, leaving the
value of an unset option undefined (conditions referencing it could not be
evaluated deterministically). *Decision:* `default` is required and must have the
option's type (`enum`: one of `values`). Option names are `[a-z0-9_-]{1,32}` and
must not start with `x-`, so the generic "x- keys may appear at any object level"
rule (§1) stays unambiguous inside `options`. Spec: SPEC-001 §6.

## D-021 — Operand grammar of `os`, `chip_ram` and `fast_ram`

SPEC-001 §5 wrote `"chip_ram": ">= <bytes>"` while SPEC-002 §6.7 talks about
encoding only the `>=` form, implying other operators exist. *Decision:* all three
take `<op> <operand>` with the six §4.2 operators; `os` operands are
`version[.revision]` digits compared with §3.2 (`">= 40.68"`), RAM operands are
decimal byte counts. The summary encodes `os` exactly only for `>=` with a pure
major version; RAM exactly only for `>=` with a multiple of 1024 bytes (rounded up
to KiB otherwise, with *complex* set). Spec: SPEC-001 §5.

## D-022 — An absent `quality` is not publishable by default

Build tools publish `tested`/`published` by default; a manifest without `quality`
is treated as below `tested` (excluded unless `--include-drafts`), and `lint`
warns about it. Conservative: forgetting the field never publishes untested work.
Spec: SPEC-001 §2 (table).

## D-023 — AGIX section bounds: zero-length sections, padding, file end

§6.3 said sections lie "within `[header_end, file_size)`", which a zero-length
section at the end of the file (e.g. an empty `SRCH` in an empty index) cannot
satisfy literally, and it did not say whether `length` includes padding.
*Decision:* `header_size ≤ offset`, `offset + length ≤ file_size` (overflow-safe),
zero-length sections are allowed and overlap nothing, `length` excludes alignment
padding, and there is no padding after the last section. Spec: SPEC-002 §6.3.

## D-024 — Deterministic AGIX writer choices

§6.10 requires byte-identical output but left several choices open: which optional
sections are emitted when empty, `first_dep`/`first_provide` of empty ranges, which
release supplies package-level fields, the layout of `CATL` lists, the content of
`GAME.extra`, how version texts are stored, and the composition of `SRCH` text.
*Decision:* fixed as listed in SPEC-002 §6.10 (summary: PROV/VIDX/CATL/GAME only
when non-empty, SRCH always; running counts for empty ranges; newest version
supplies package fields; one CATL list per package in package order, NONE when
empty; ids as sorted `key=value` lines; version text as written; SRCH fields in
§6.9 order, one element per list item). Readers do not depend on these choices
beyond §6.11; they matter for cross-implementation byte comparisons of writers.

## D-025 — Canonical dump: absent `prov` version and empty category lists

Appendix A said a `NONE` strref prints `?` but explicitly specified `-` only for the
`dep` version. *Decision:* the `prov` version also prints `-` when absent
(consistency with `dep`), and a package without categories prints an empty
categories field. Other NONE strrefs (e.g. `game` developer) still print `?`.
Spec: SPEC-002 Appendix A.

## D-026 — Key rotation statements: repeated `add`/`revoke`, serial range

§4.3 showed one `add` and one `revoke` line but the release syntax it reuses allows
each key once. *Decision:* `add` and `revoke` may repeat (at least one in total);
all other keys appear once; `serial` is 1..99999999 to match the 8-digit file name.
The self-revocation rule is checked as: if any valid signer revokes itself and the
statement adds keys, at least two distinct trusted keys must have signed.
Spec: SPEC-002 §4.3.

## D-027 — whdload.de import: date versions, `discovered` quality, overlay merge

The whdload.de listings give title, install archive, size, release date, authors and
HOL/Lemon ids, but no install version, and robots.txt disallows `/*.lha$`, so the
install archive digest cannot be obtained by the importer. *Decision:* imported
manifests use the release date as `version` (`YYYY.MM.DD`, monotonic per install),
`quality: "discovered"`, `depends: ["whdload"]`, `game.data: "user"`, no sources and
no install steps; everything else not listed on the site is omitted. Overlays merge
field by field (objects recursively, other values replace, `null` deletes). The
importer never downloads install archives from a host whose robots.txt disallows
them, even with `--fetch-installs`. Spec: SPEC-006 §11.

## D-028 — Private key file format and signing workflow (tooling)

Private keys are stored as a text file with a line `ed25519-seed:<64 hex>` (the
32-byte RFC 8032 seed; comment lines start with `#`), mode 0600, by default under
`~/.config/amiget-repo/keys/` (outside any repository). `build` never signs
implicitly: signing requires `build --sign-with <key>` or the separate
`sign --key <key>` step. Public keys use the SPEC-002 `ed25519:<hex>` form and are
published informationally as `keys/<keyid>.pub`. Not a client-visible format.

## D-029 — `from: "."` for copy_tree and copy_glob

Archives without a single top-level directory (common on Aminet) could not be
installed with one `copy_tree`, because a source path must be non-empty.
*Decision:* `copy_tree` and `copy_glob` accept `from: "."`, meaning the root of
the extracted source tree. Other operations keep the strict source-path grammar.
Spec: SPEC-001 §9.1. Implemented in both the client and `amiget_repo`.

## D-030 — `archive: "lha"` means a plain LHA archive

Some Aminet files (e.g. `util/arc/lha.run`) are self-extracting executables with
embedded LHA data. The inspection tools can read them, but a client would need an
executable-format scanner to locate the archive. *Decision:* in format 1,
`archive: "lha"` denotes a plain archive whose first header is at offset 0; the
client rejects anything else explicitly. A separate archive type may be added in a
later format revision.

## D-031 — Licence

Code (tooling and client) is GPL-3.0-or-later; SPEC documents are CC BY 4.0;
shared vectors, JSON schemas and synthetic test data are CC0-1.0 so other
implementations can embed them. Package metadata imported from third-party
sources is not covered by the code licence. Rationale and alternatives
(MPL-2.0, BSD-2-Clause): amiget-client C-017. This replaces the provisional
BSD-2-Clause label previously in `pyproject.toml`.
