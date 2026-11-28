# SPEC-002 — Repositories, release manifests and the AGIX catalogue

Status: **Normative, version 1** (draft until the first public release)
Applies to: `amiget_repo` (producer), `amiget` client (consumer)

## 1. Static layout

A repository is a tree of static files served over HTTP(S), FTP or read from a
local directory. No dynamic server is required.

```
<base>/
├── release                       signed release manifest (text, §3)
├── release.sig                   detached signatures (§4)
├── keys/                         informational public keys and key-rotation statements
│   ├── <keyid>.pub
│   └── rotation-<serial 8 digits> (+ .sig)
├── artifacts/                    repository-hosted redistributable artifacts (content addressed)
│   └── <first 2 hex of sha256>/<sha256>
└── snapshots/
    └── <sequence, 8 decimal digits>/
        ├── index.agix            binary catalogue (§6)
        └── packages/<ns>/<name>/<epoch>-<upstream>-<revision>.json
```

* `<ns>` is `pkg` for un-namespaced packages and the namespace otherwise
  (`game`, …). Paths inside the snapshot are *referenced from the index*;
  clients MUST NOT construct them but use the path stored in the AGIX version
  record.
* A snapshot directory is immutable once published. A new publication creates a
  new snapshot with a strictly larger sequence number.
* Publishers SHOULD keep at least the previous snapshot available for some time
  so clients that fetched `release` just before a publication can finish.

All repository paths are ASCII. The tools MUST reject two paths that differ only
in letter case (clients cache them on case-insensitive Amiga filesystems).

## 2. Repository identity

A repository identity is a reverse-DNS-like string
`[a-z0-9-]+(\.[a-z0-9-]+)+`, e.g. `org.amiget.main`. It is chosen by the
publisher and appears in the release manifest and in the index `META` section.
The client stores the identity when a repository is added and rejects releases
for a different identity.

A **local alias** (`official`, `mygames`) is chosen by the user: `[a-z0-9-]{1,24}` (it is used in file names such as `Repos/<alias>.repo`, which must fit the 30-character OFS/FFS name limit).

## 3. Release manifest

`release` is UTF-8 text, LF line endings, at most 64 KiB. Each line is
`key: value`. Keys are lowercase `[a-z0-9-]+`, each appears at most once, value
is the rest of the line after `": "`. Empty lines and lines starting with `#` are
ignored. Unknown keys are ignored, **except** keys starting with `critical-`,
which cause rejection by clients that do not understand them.

| Key | Required | Meaning |
|---|---|---|
| `amiget-release` | yes, first line | Format version, `1` |
| `repository` | yes | Repository identity |
| `sequence` | yes | Decimal, 1 ≤ n ≤ 4294967295, strictly increasing per publication |
| `snapshot` | yes | `snapshots/<8 digits>`; the digits equal `sequence` |
| `index` | yes | Path of the index relative to base |
| `index-size` | yes | Byte size of the index |
| `index-sha256` | yes | SHA-256 of the index, lowercase hex |
| `created` | yes | ISO-8601 UTC timestamp `YYYY-MM-DDTHH:MM:SSZ`, informational |
| `valid-until` | no | ISO-8601 UTC timestamp, see §5.3 |
| `key-rotation` | no | Path of the newest key-rotation statement (§4.3) |

The release is the *only* signed file. Everything else is bound to it by hashes:
release → index (`index-sha256`) → manifests (AGIX manifest digests) → source
artifacts (manifest `sha256`).

## 4. Signatures and trust

### 4.1 Algorithms

* Content integrity: SHA-256 (FIPS 180-4).
* Signatures: Ed25519 (RFC 8032, pure Ed25519, no prehash) over the **exact
  bytes** of `release`.
* Key ID: the first 8 bytes of SHA-256(32-byte raw public key), as 16 lowercase
  hex characters.

The client uses Monocypher (`crypto_ed25519_check`) and the server uses
`cryptography` (OpenSSL). No custom primitives are implemented except SHA-256,
which follows FIPS 180-4 and is verified against NIST vectors in both test suites.

### 4.2 `release.sig`

```
amiget-signature: 1
signature: <keyid> <128 hex characters>
signature: <keyid> <128 hex characters>
```

A release is **accepted** when at least one signature line is a valid Ed25519
signature by a key in the client's trusted key set for that repository and the
key ID matches the key. Signature lines from unknown keys are ignored. Malformed
lines cause rejection of the whole file.

Public keys are written as `ed25519:<64 hex>` in key files.

### 4.3 Trust configuration and key rotation

* Trust is configured **explicitly** by the user when adding a repository
  (`amiget repo add <alias> <url> --key ed25519:<hex>` or `--key-file`). The
  client MUST NOT trust a key because it was downloaded from the repository —
  files in `keys/` are informational.
* Key rotation statement (`keys/rotation-NNNNNNNN`):

  ```
  amiget-key-rotation: 1
  repository: org.amiget.main
  serial: 3
  add: ed25519:<hex>
  revoke: <keyid>
  ```

  signed like a release (`rotation-NNNNNNNN.sig`). The line syntax is that of
  §3; `add` and `revoke` may each appear any number of times (at least one of
  them in total), all other keys at most once; `serial` is 1..99999999 and
  `NNNNNNNN` is its 8-digit form (D-026). A statement signed by a
  currently trusted key and with `serial` greater than the last applied serial
  may be applied. Format 1 clients MAY implement automatic application; the
  reference client currently implements it only as an explicit command
  (see ROADMAP). A key MUST NOT be able to revoke itself and add a replacement in
  the same statement unless another trusted key also signs it (prevents a single
  stolen key from locking out the publisher) — clients that cannot check this
  MUST NOT auto-apply rotations.

### 4.4 Rollback, freeze and replay

* The client stores, per repository, the **last accepted sequence number**. A
  release with a *lower* sequence is rejected (`ROLLBACK_REJECTED`). An *equal*
  sequence is accepted only if `index-sha256` is identical (idempotent refresh);
  otherwise it is rejected as equivocation.
* A user may explicitly accept an older release with
  `amiget update --allow-rollback <alias>`.
* **Freeze attacks** (a mirror keeps serving an old but validly signed release)
  cannot be detected by sequence numbers alone. `valid-until` limits the window
  *if the clock is trustworthy*. Many Amigas have no battery-backed clock;
  the client therefore:
  * treats a clock as **unreliable** when the system date is before
    2020-01-01 or before the newest `created` timestamp it has accepted;
  * with a reliable clock, rejects releases past `valid-until` (`RELEASE_EXPIRED`,
    overridable with `--allow-expired`);
  * with an unreliable clock, accepts but warns that freshness cannot be checked.
* Replay of an older signed release to a fresh client (no stored sequence) cannot
  be detected. Initial bootstrap SHOULD be done from a trustworthy medium.

## 5. Client update procedure

1. Download `release` and `release.sig` into
   `AMIGET:Indexes/<alias>/new/` (sizes limited to 64 KiB each).
2. Verify signatures (§4.2), identity, sequence (§4.4), `valid-until` (§4.4).
3. If `index-sha256` equals the active index, stop: up to date.
4. Download the index to `new/index.agix`, enforcing `index-size` as a hard limit
   while downloading; verify size and SHA-256.
5. Structurally validate the whole AGIX file (§6.9) and check that its `META`
   identity and sequence equal the release.
6. Activate atomically-in-effect: the client keeps `Indexes/<alias>/current/`
   and `Indexes/<alias>/new/`; activation renames `current` → `old`, `new` →
   `current`, then deletes `old`. A crash at any point leaves either `current`
   or `old`+`new` with complete, verified content; the client repairs this state
   at startup (prefer `new` only if it carries a `VERIFIED` marker written in
   step 5, else `old`).
7. Store the accepted sequence and `created`.

Failure at any step leaves the previously active index in use.

## 6. AGIX binary catalogue, format 1

### 6.1 Conventions

* All integers are **big-endian unsigned** (`u8`, `u16`, `u32`).
* All offsets are absolute byte offsets from the start of the file unless stated.
* Maximum file size: 2³² − 1 bytes.
* `NONE` = `0xFFFFFFFF`.
* A **string reference** (`strref`) is a `u32` byte offset relative to the start
  of the `STRS` section data, or `NONE`.
* Implementations MUST NOT map native structures onto file bytes; every field is
  decoded explicitly.
* Writers MUST produce byte-identical output for identical input (§6.10).

### 6.2 Header (32 bytes at offset 0)

| Off | Type | Field | Value |
|---|---|---|---|
| 0 | u8[4] | magic | `AGIX` |
| 4 | u16 | major | `1` — readers MUST reject other majors |
| 6 | u16 | minor | `0` — readers MUST accept higher minors |
| 8 | u32 | header_size | `32` (readers accept ≥ 32 and skip the remainder) |
| 12 | u32 | file_size | Total file size; MUST equal the actual size |
| 16 | u32 | section_count | Number of section directory entries, 1..4096 |
| 20 | u32 | section_dir_offset | Offset of the directory (normally 32) |
| 24 | u32 | flags | `0` in format 1.0; readers MUST reject unknown bits |
| 28 | u32 | reserved | `0` |

### 6.3 Section directory

`section_count` entries of 20 bytes:

| Off | Type | Field |
|---|---|---|
| 0 | u8[4] | type (four ASCII characters) |
| 4 | u32 | offset |
| 8 | u32 | length (bytes) |
| 12 | u32 | count (records; `0` for unstructured sections) |
| 16 | u32 | record_size (`0` for unstructured sections) |

Rules: every section is 4-byte aligned, lies within `[header_end, file_size)`
(precisely: `header_size ≤ offset` and `offset + length ≤ file_size`, computed
without overflow; a zero-length section may have `offset = file_size`),
does not overlap any other section or the directory (zero-length sections
overlap nothing), and each type appears at most once. `length` excludes the
alignment padding that may follow a section; there is no padding after the last
section, so `file_size` equals the end of the last section (D-023). For record sections `count × record_size = length` (computed with
overflow checks) and `record_size ≥` the size defined below; readers ignore
trailing bytes of larger records (minor-version extensions). Unknown section
types are ignored.

Required sections: `META`, `STRS`, `PKGS`, `VERS`, `DEPS`.
Optional sections: `PROV`, `VIDX`, `CATL`, `GAME`, `SRCH`.

### 6.4 `STRS` — string table (unstructured)

Concatenated entries: `u16 length` followed by `length` bytes of UTF-8 (no NUL).
The entry at offset 0 MUST be the empty string (`00 00`). Writers store each
distinct string once, in ascending bytewise order after the empty string.
A `strref` is valid iff `ref + 2 ≤ length(STRS)` and
`ref + 2 + len ≤ length(STRS)`. (Readers need not verify that a ref points to an
entry boundary; a mis-pointed ref yields garbage text but never out-of-bounds
access. `agix verify` checks boundaries.)

### 6.5 `META` — key/value pairs (record_size 8)

| Off | Type | Field |
|---|---|---|
| 0 | strref | key |
| 4 | strref | value |

Sorted by key bytes. Required keys: `repository` (identity), `sequence`
(decimal), `generator` (free text). Optional: `created`, `title`.

### 6.6 `PKGS` — package directory (record_size 32)

Sorted strictly ascending by the bytes of `id` (no duplicates). Binary search by
ID is the primary lookup.

| Off | Type | Field |
|---|---|---|
| 0 | strref | id (full ID including namespace) |
| 4 | strref | name |
| 8 | strref | summary |
| 12 | u32 | first_version (index into `VERS`) |
| 16 | u32 | version_count (≥ 1) |
| 20 | u8 | kind: 0 software, 1 game, 2 meta, 3 external |
| 21 | u8 | flags: bit0 has game metadata |
| 22 | u16 | reserved (0) |
| 24 | u32 | categories: byte offset into `CATL`, or `NONE` |
| 28 | u32 | game: record index into `GAME`, or `NONE` |

The versions of package *i* are the contiguous `VERS` records
`[first_version, first_version + version_count)`, ordered **newest first** by
SPEC-001 §3.2 (including revision). Package version ranges are contiguous and
appear in package order.

### 6.7 `VERS` — versions (record_size 96)

| Off | Type | Field |
|---|---|---|
| 0 | u32 | package (index into `PKGS`) |
| 4 | strref | upstream version |
| 8 | u32 | epoch |
| 12 | u32 | revision |
| 16 | strref | manifest path (relative to repository base) |
| 20 | u32 | manifest size |
| 24 | u8[32] | manifest SHA-256 |
| 56 | u32 | first_dep (index into `DEPS`) |
| 60 | u32 | dep_count |
| 64 | u32 | first_provide (index into `PROV`) |
| 68 | u32 | provide_count |
| 72 | u16 | min_os (exec version, 0 = none) |
| 74 | u8 | chipset_mask: bit0 OCS, bit1 ECS, bit2 AGA; 0 = unrestricted |
| 75 | u8 | compat_flags: bit0 *complex* (summary is incomplete; evaluate the manifest), bit1 RTG required |
| 76 | u32 | cpu_features required (bit0 isa020, bit1 fpu, bit2 fpu-6888x, bit3 mmu, bit4 mul64, bit5 movep) |
| 80 | u32 | cpu_models allowed: bit0 68000 … bit5 68060; 0 = unrestricted |
| 84 | u32 | min_chip_ram (KiB) |
| 88 | u32 | min_fast_ram (KiB) |
| 92 | u32 | flags: bit0 has variants, bit1 has user sources (needs user-supplied data) |

The **compatibility summary** (offsets 72–91) is derived from the manifest's
top-level `requires` condition: when it is a single predicate or an `all` of
predicates of kinds `os` (`>=` only), `cpu`, `cpu_feature`, `chipset`, `rtg`
(true), `chip_ram`/`fast_ram` (`>=` only), the summary is exact. Otherwise the
writer sets *complex* and encodes whatever top-level conjuncts it can. Readers use
the summary for filtering only; installation always evaluates the manifest.

### 6.8 `DEPS` — dependency atoms (record_size 16)

| Off | Type | Field |
|---|---|---|
| 0 | u8 | kind: 0 depends, 1 recommends, 2 suggests, 3 conflicts, 4 replaces |
| 1 | u8 | op: 0 none, 1 `=`, 2 `!=`, 3 `<`, 4 `<=`, 5 `>`, 6 `>=` |
| 2 | u16 | clause (index of the dependency string within its field) |
| 4 | u16 | alt (index of the alternative within the clause) |
| 6 | u16 | reserved (0) |
| 8 | strref | target |
| 12 | strref | version (`NONE` iff op = 0) |

Records of one version are sorted by (kind, clause, alt, original order of
constraints). An alternative with *n* constraints is *n* records with equal
(kind, clause, alt, target); an alternative with no constraint is one record with
op 0. `clause` and `alt` start at 0 and are consecutive.

### 6.9 Optional sections

**`PROV`** (record_size 12): `u32 version index`, `strref target`,
`strref version` (`NONE` if unversioned). Records of one version are contiguous
(referenced from `VERS`).

**`VIDX`** (record_size 8): `strref target`, `u32 version index` — one record per
`PROV` record, sorted by (target bytes, package ID bytes, version newest first).
Used to find providers of a capability by binary search.

**`CATL`** (unstructured): lists of `u16 count` followed by `count × u16` category
numbers; category number *n* is the *n*-th entry in the sorted list of distinct
categories, which is stored at the start of `CATL` as `u16 total` followed by
`total × strref`. `PKGS.categories` points to a list.

**`GAME`** (record_size 64):

| Off | Type | Field |
|---|---|---|
| 0 | strref | title |
| 4 | strref | alternative titles (joined with `\n`) |
| 8 | strref | developer |
| 12 | strref | publisher |
| 16 | strref | genres (lowercase, joined with `\n`) |
| 20 | strref | languages (ISO 639-1, joined with `\n`) |
| 24 | strref | extra (`key=value` lines: external identifiers, etc.) |
| 28 | u16 | year (0 unknown) |
| 30 | u8 | players max (0 unknown) |
| 31 | u8 | chipset mask: bit0 OCS, bit1 ECS, bit2 AGA, bit3 CD32 (0 unknown) |
| 32 | u8 | controls mask: bit0 joystick, bit1 mouse, bit2 keyboard, bit3 CD32 pad, bit4 lightgun (0 unknown) |
| 33 | u8 | flags: bit0 requires user-supplied game data, bit1 game data freely redistributable |
| 34 | u16 | minimum WHDLoad version (0 unknown) |
| 36 | u32 | min chip RAM KiB (0 unknown) |
| 40 | u32 | min fast RAM KiB (0 unknown) |
| 44 | u32 | cpu features (as `VERS`) |
| 48 | u32 | package index |
| 52 | u8[12] | reserved (0) |

`NONE` strrefs mean unknown. Unknown values MUST remain unknown — writers MUST
NOT invent defaults.

**`SRCH`** (unstructured): sequence of entries in package order:
`u32 package index`, `u16 length`, `length` bytes. The bytes are the package ID,
name, summary, categories, and for games title, alternative titles, genres,
developer and publisher, joined with `\n` and ASCII-lowercased (bytes `A`–`Z`
→ `a`–`z`, other bytes unchanged). Clients search by streaming this section
through a fixed buffer and matching case-folded query terms.

### 6.10 Determinism

Given identical manifests and identical META values, writers MUST produce
identical bytes: strings sorted and deduplicated, packages sorted by ID, versions
newest first, dependency records in manifest order, sections in the order
`META STRS PKGS VERS DEPS PROV VIDX CATL GAME SRCH` with no padding other than
4-byte alignment (zero bytes). `created` in META is the only time-dependent
value and is taken from the release creation time.

The following choices are fixed for format 1.0 writers (D-024); readers MUST NOT
depend on them except where §6.11 says so:

* The required sections are always written (possibly with zero records).
  `PROV` and `VIDX` are written iff at least one version has a provide, `CATL`
  iff at least one package has a category, `GAME` iff at least one package has
  a `game` object; `SRCH` is always written.
* `first_dep`/`first_provide` of a version with no records equal the number of
  records written for the preceding versions.
* `PKGS` name, summary, kind, categories and game record, and the `SRCH` text,
  are taken from the package's newest version.
* `PKGS.categories` is `NONE` for a package without categories; otherwise it
  points to that package's own list (lists appear in package order after the
  category table; categories in manifest order). `GAME` records appear in
  package order.
* `DEPS.version` and `PROV.version` hold the version text as written in the
  manifest (e.g. `2.1_3`, `1:0.9`). `PROV` records of a version are in manifest
  order; `VIDX` ties are broken by `PROV` index.
* `GAME.extra` is `game.ids` as `key=value` lines sorted by key, or `NONE`
  without ids; list fields (alternative titles, genres, languages) keep manifest
  order; an empty list is `NONE`.
* `SRCH` text: the fields named in §6.9 in that order, list-valued fields
  (categories, alternative titles, genres) contributing one element each,
  absent fields omitted.

### 6.11 Validation (clients and tools)

Before activation, a client validates the complete file:

1. header fields, `file_size`, directory bounds, alignment, overlap, required
   sections, record sizes and `count × record_size` (checked multiplication);
2. every `strref` in every record is in bounds;
3. `PKGS` strictly sorted by ID; every `first_version + version_count` (checked
   addition) ≤ `VERS.count`, ranges contiguous and in order, each version's
   `package` field refers back;
4. `first_dep + dep_count` ≤ `DEPS.count`; same for provides; enum fields in range;
5. `VIDX`, `CATL`, `GAME`, `SRCH` references in bounds.

Validation streams the file with bounded memory. After validation, readers still
bounds-check every access (defence in depth against a modified file on disk).

### 6.12 Memory model (informative)

A reader holds the header, the section directory and a small fixed block cache
(the reference client uses 4 × 1 KiB). Lookup by ID costs ⌈log₂ n⌉ record reads
plus string reads; text search streams `SRCH` once. Working memory is independent
of the number of packages.

## 7. Multiple repositories

Per repository the client stores: alias, identity, base URL or local path,
trusted keys, priority (integer, higher wins, default 100), enabled flag, last
accepted sequence and `created`.

* An installed package remembers its **origin repository** (alias *and*
  identity). Upgrades consider only the origin repository unless the user
  requests `--from <alias>`.
* For new installations, if an ID exists in several enabled repositories, the
  candidate from the highest-priority repository is chosen; equal priority is an
  error requiring `pkg@alias`. Dependencies prefer the repository of the package
  that requires them, then priority.
* A package from a different repository never silently replaces an installed
  package with the same ID.

## 8. Repository-hosted artifacts

Artifacts in `artifacts/` are addressed by SHA-256 and never change. A manifest
source `{ "kind": "repo", "path": "artifacts/ab/ab…", "sha256": "ab…" }` is
fetched relative to the repository base. Only artifacts whose license permits
redistribution may be placed there (SPEC-001 §2.2).

## 9. Publication rules (tools)

* A published release (ID, epoch, version, revision) is immutable: if the
  previous snapshot contains the same release with a different manifest digest,
  `build` fails.
* Packages with `quality` below `tested` are excluded unless
  `--include-drafts` is given (development repositories only).
* Builds MUST be reproducible (§6.10).

## Appendix A — Canonical AGIX text dump (normative for tests)

Both implementations provide a dump tool (`amiget-repo agix-dump`,
`amiget-agixdump`) producing this exact UTF-8, LF-terminated text from an index
file. Cross-language tests compare dumps byte for byte.

Escaping in every field: `\` → `\\`, TAB → `\t`, LF → `\n`, CR → `\r`, other
bytes < 0x20 → `\xHH` (lowercase hex). A `NONE` string reference prints as `?`.
Fields are separated by a single TAB. The full version text is
`[epoch:]upstream_revision` with the epoch omitted when 0.

```
agix <major>.<minor>
meta <key> <value>                                   (one per META record, in file order)
pkg <id> <kind> <name> <summary> <categories>       kind: software|game|meta|external; categories joined with "," (empty field if NONE)
game <id> <title> <alt titles joined ";"> <developer> <publisher> <genres ","> <languages ","> <year> <players> <chipset_mask> <controls_mask> <flags> <whdload_min> <chip_kib> <fast_kib> <cpu_features>
ver <id> <fullversion> <manifest path> <manifest size> <sha256 hex> <min_os> <chipset_mask> <compat_flags> <cpu_features> <cpu_models> <chip_kib> <fast_kib> <flags>
dep <id> <fullversion> <kind> <clause> <alt> <target> <op> <version>
prov <id> <fullversion> <target> <version>
srch <id> <text>
end <package count> <version count>
```

* Numbers are decimal. `dep` kind: `depends|recommends|suggests|conflicts|replaces`;
  op: `-` for none, otherwise the operator text; version `-` when absent. The
  `prov` version is likewise `-` when absent (`NONE`), not `?` (D-025).
* A `pkg` line whose `PKGS.categories` is `NONE` ends with an empty
  categories field (the line ends with a TAB).
* Order: `agix`, all `meta`; then per package in index order: `pkg`, `game` (if
  any), then per version: `ver`, its `dep` lines, its `prov` lines; then all
  `srch` lines in section order; then `end`.
* Genre and language lists in `game` are the stored `\n`-joined strings with `\n`
  replaced by `,` (alt titles by `;`); a `NONE` list prints `?`.
