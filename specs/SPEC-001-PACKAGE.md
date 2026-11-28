# SPEC-001 — Package manifests

Status: **Normative, version 1** (draft until the first public release)
Applies to: `amiget_repo` (server tools), `amiget` client
JSON Schema: [`schemas/package-manifest-1.schema.json`](../schemas/package-manifest-1.schema.json)

The key words MUST, MUST NOT, SHOULD, SHOULD NOT and MAY are used as in RFC 2119.

## 1. Overview

A **package release** is an immutable installation recipe for one version of one
piece of software. It is normally *not* a repackaged archive: it references the
original upstream distribution (Aminet, whdload.de, the author's site) by URL
and SHA-256, and describes declaratively how to install it.

A manifest is a UTF-8 JSON document (RFC 8259). Implementations MUST reject:

* duplicate object keys,
* unknown top-level keys (forward compatibility is handled through `format`),
* unknown recipe operations, condition predicates, source kinds or archive types,
* nesting deeper than 32 levels,
* manifests larger than 1 MiB (an implementation limit to bound parser memory;
  real manifests are a few KiB).

Unknown keys inside the `x-` namespace (any key starting with `x-`) MAY appear at
any object level and MUST be ignored by the client. They exist for tooling.

## 2. Identity

| Field | Type | Required | Meaning |
|---|---|---|---|
| `format` | integer | yes | Manifest format version. This document defines `1`. |
| `id` | string | yes | Package ID, see §2.1 |
| `name` | string | yes | Human-readable name, ≤ 128 bytes |
| `kind` | string | no | `software` (default), `game`, `meta`, `external` |
| `version` | string | yes | Upstream version, see §3 |
| `revision` | integer ≥ 1 | yes | Packaging revision |
| `epoch` | integer ≥ 0 | no | Version epoch, default 0 |
| `summary` | string | yes | One line, ≤ 160 bytes |
| `description` | string | no | Free text |
| `categories` | array of string | yes (may be empty) | e.g. `"libraries/gui"`. Lowercase `[a-z0-9-]` segments separated by `/` |
| `license` | object | yes | §2.2 |
| `homepage` | string (URL) | no | |
| `authors` | array of string | no | |
| `maintainers` | array of string | no | Packagers |
| `provenance` | object | no | Free-form import provenance (`importer`, `source`, `retrieved`, …) |
| `quality` | string | no | `discovered`, `draft`, `validated`, `tested`, `published`. Repository build tools publish only `tested`/`published` by default; an absent `quality` counts as below `tested` (D-022). The client ignores this field. |

### 2.1 Package ID grammar

```
package-id = [ namespace ":" ] name
namespace  = "game" | "api"
name       = lower-alnum *( lower-alnum / "-" / "." / "+" )     ; 1..64 bytes
lower-alnum = %x61-7A / %x30-39                                  ; a-z 0-9
```

* `game:` — WHDLoad games and other game packages (SPEC-006).
* `api:` — **virtual capabilities only**. No package may have an `api:` ID; such
  names appear only in `provides` and in dependencies (e.g. `api:bsdsocket`).
* No namespace — ordinary software.

The namespace set is closed in format 1. Adding a namespace requires a format
revision so that older clients reject rather than misinterpret it.

**Disambiguation from AmigaDOS paths.** A package reference on the command line is
*always* parsed as a package reference. `game:turrican2` is never interpreted as
a volume or assign. Local files are only accepted through explicit options
(`--manifest <path>`, `--source <id>=<path>`). Because names are restricted to
lowercase letters, digits and `-.+`, and namespaces are a closed list, an ID can
never contain `/` and can contain at most one `:`.

**Disambiguation from repositories.** A package reference MAY be qualified with a
repository alias using `@`: `mui@official`, `game:turrican2@mygames`. `@` is not
allowed in package IDs or aliases.

### 2.2 License

```json
"license": { "spdx": "MIT", "name": "MIT", "redistributable": true, "notes": "…" }
```

* `name` (required): a human-readable license name ("Freeware", "Shareware",
  "Public Domain", "GPL-2.0-or-later", "Commercial").
* `spdx` (optional): SPDX expression when one applies.
* `redistributable` (required, boolean): whether the repository may mirror the
  upstream artifacts. Repository tools MUST refuse to mirror (`kind: "repo"`
  sources) artifacts of packages with `redistributable: false`.

### 2.3 Immutability

A published release `(id, epoch, version, revision)` MUST never change. Any change
to the manifest content — recipe, sources, checksums, dependencies — requires a
new `revision` (or a new version). Repository tools enforce this by comparing
against previously published manifests (SPEC-002 §9).

## 3. Versions

### 3.1 Syntax

```
upstream     = 1*( ALPHA / DIGIT / "." / "+" / "-" / "~" )    ; must start with a digit or letter
full-version = [ epoch ":" ] upstream [ "_" revision ]
epoch        = 1*DIGIT
revision     = 1*DIGIT
```

Underscore and colon are *excluded* from upstream versions, which makes the
textual full form unambiguous. (Debian uses `-` to separate the packaging
revision, but Amiga upstream versions such as `1.0-beta2` contain hyphens; see
DECISIONS.md D-004.) Packagers normalise an upstream `_` to `.`.

Examples: `1.0`, `1.0a`, `2.04`, `5.10`, `2026.11.28`, `1.0-beta2`,
`1:3.9_2` (epoch 1, upstream 3.9, revision 2).

### 3.2 Comparison algorithm

Two full versions are compared by:

1. epoch, numerically (absent = 0);
2. upstream, by the algorithm below;
3. revision, numerically — **only if both sides specify a revision**. A
   constraint that omits the revision matches all revisions (§4.3). For total
   ordering of releases (which always have a revision) the revision always
   participates.

**Upstream comparison.** Each upstream string is split into a sequence of
*parts*:

* a maximal run of ASCII digits → `NUM(value)` (leading zeros ignored; values of
  arbitrary length are compared by stripping leading zeros, then by length, then
  lexically — no integer overflow is possible);
* a maximal run of ASCII letters → `PRE(rank)` if the run, compared
  case-insensitively, is one of the *prerelease words*, otherwise
  `ALPHA(text)`;
* a `~` character → `PRE(0)`;
* `.`, `-` and `+` are separators and produce no part.

Prerelease words and ranks: `dev`=1, `alpha`=2, `beta`=3, `pre`=4, `rc`=5.
Single letters (`a`, `b`, …) are **not** prerelease words: in Amiga practice
`1.0a` is a later release than `1.0`.

Parts are compared pairwise from the left. When one sequence is exhausted it
yields `END`. Kinds are ordered:

```
PRE  <  END  <  ALPHA  <  NUM
```

Within a kind: `PRE` by rank; `ALPHA` by ASCII case-insensitive comparison
(`a` < `b`; shorter prefix first); `NUM` numerically. The first difference
decides; if both reach `END` simultaneously the upstream versions are equal.

Consequences (all are in the shared test vectors):

```
1.0~beta < 1.0-dev1 < 1.0alpha < 1.0-beta2 < 1.0beta10 < 1.0rc1 < 1.0
1.0 < 1.0a < 1.0b < 1.0.1 < 1.1
2.4 = 2.04            (numeric; a repository MUST NOT contain both)
5.9 < 5.10
1.0 < 1.0.0
2026.11.28 > 2026.2.1
1:0.1 > 9.9
```

Two release versions of one package that compare *equal* (e.g. `2.4` and `2.04`)
MUST be rejected by repository tools.

**Shared vectors.** `specs/vectors/versions.txt` is authoritative. Each
non-comment line is `A OP B` with `OP` in `<`, `=`, `>`. Both implementations
MUST pass every line, and for each line the inverse relation for `B` vs `A`.

## 4. Dependencies

### 4.1 Fields

| Field | Semantics |
|---|---|
| `depends` | Required. Must be satisfied before installation. |
| `recommends` | Installed by default; the user may decline with `--no-recommends`. Unsatisfiable recommends produce a warning, not an error. |
| `suggests` | Shown to the user only. |
| `conflicts` | The named packages/capabilities must not be installed at the same time. |
| `replaces` | This package supersedes the named package; resources owned by it may be transferred during the transaction (SPEC-004 §6). A `replaces` entry without a matching `conflicts` entry is a lint warning. |
| `provides` | Capabilities provided, e.g. `"api:bsdsocket = 4"` or `"amitcp"`. |

Each field is an array of *dependency strings*. A metapackage is a package with
`kind: "meta"`, no sources and no install steps.

### 4.2 Grammar

```
dependency  = alternative *( WSP* "|" WSP* alternative )
alternative = target [ WSP* constraint *( WSP* "," WSP* constraint ) ]
target      = package-id / capability
capability  = package-id                 ; any ID; "api:" IDs are capability-only
constraint  = op WSP* full-version
op          = ">=" / "<=" / ">" / "<" / "=" / "!="
provide     = target [ WSP* "=" WSP* full-version ]
```

Examples:

```
mui >= 3.8
amissl >= 5.0, < 6.0
roadshow | miami | amitcp
api:bsdsocket
api:bsdsocket >= 4
```

* All constraints within one alternative must hold (AND).
* At least one alternative must hold (OR).
* `conflicts` and `replaces` entries MUST NOT use alternatives.
* A target is satisfied by an installed/selected package with that ID, or by any
  package whose `provides` names that target. A `provides` entry without a
  version satisfies only unversioned requirements on that target.
* Whitespace is insignificant except inside tokens. Implementations MUST reject
  empty alternatives, unknown operators, trailing commas and invalid versions.

### 4.3 Constraint matching

A constraint `op V` matches a candidate version `C` by comparing `C` to `V` with
§3.2, where the revision participates only if `V` specifies one:
`>= 1.0` matches `1.0_1` and `1.0_7`; `= 1.0_2` matches only revision 2;
`<= 1.0` matches `1.0_9`.

### 4.4 External components

A package of `kind: "external"` describes software that amiget never installs
itself but can **detect** (ROM images, the operating system, commercial software
installed by hand, a TCP/IP stack). It has `probes` (§8) and no install steps.
Dependencies on it are written normally (`roadshow >= 1.13`); the resolver treats
it as satisfied when a probe succeeds at resolution time. Detection results are
never cached across transactions (they are revalidated on every resolution).

## 5. Compatibility conditions

The top-level `requires` field (and `when` on variants, sources and install
steps) contains a **condition**:

```
condition = { "all": [condition, …] }
          | { "any": [condition, …] }
          | { "not": condition }
          | { "os": "<op> <version>" }          e.g. ">= 37"  (exec.library version)
          | { "cpu": ["68000", "68010", …] }    true if the CPU model is one of these
          | { "cpu_feature": "<feature>" }
          | { "chipset": ["ocs", "ecs", "aga"] } true if the chipset is one of these
          | { "rtg": true | false }
          | { "chip_ram": "<op> <bytes>" }        e.g. ">= 524288"
          | { "fast_ram": "<op> <bytes>" }
          | { "option": "<name>", "equals": <json scalar> }
          | { "variant": "<variant-id>" }
          | { "platform": "amigaos" }
```

Each predicate object has exactly one predicate key (plus `equals` for
`option`). In `os`, `chip_ram` and `fast_ram`, `<op>` is one of the §4.2
operators, optionally surrounded by whitespace; the `os` operand is
`1*DIGIT [ "." 1*DIGIT ]` (exec version[.revision], compared with §3.2), the
RAM operand is a decimal byte count (D-021). Nesting depth of conditions is limited to 8. An empty `all` is true,
an empty `any` is false.

**CPU model** values: `68000`, `68010`, `68020`, `68030`, `68040`, `68060`.
**CPU features** are *not* a linear hierarchy:

| Feature | Meaning | Present on |
|---|---|---|
| `isa020` | 68020 user-mode ISA (32-bit mul/div, bitfields, extended addressing) | 020, 030, 040, 060 |
| `fpu` | Any hardware FPU usable for basic FP instructions | 68881/68882, full 040, full 060 |
| `fpu-6888x` | Full 68881/68882 instruction set in hardware (transcendentals) | 68881/68882 only |
| `mmu` | Paged MMU | 030 (non-EC), 040/060 (non-EC/LC), 020+68851 |
| `mul64` | 64-bit MULx.L/DIVx.L in hardware | 020, 030, 040 |
| `movep` | MOVEP in hardware | 68000–68040 |

The 68060 lacks `mul64`/`movep` in hardware (they are emulated by
`68060.library`) and the 68040/060 lack `fpu-6888x`. Detection details are in
the client's platform documentation.

`os` versions are exec.library versions: 34 = 1.3, 37 = 2.04, 39 = 3.0, 40 = 3.1,
44 = 3.5, 45 = 3.9, 46/47 = 3.1.4/3.2.

Conditions MUST be evaluated deterministically from (a) the detected system
profile, (b) user overrides in `AMIGET:Config/amiget.conf`, (c) selected install
options and variant. Unknown hardware facts make the predicate **false** for
positive predicates and the overall result is reported as "unknown" to the user,
who may override with `--assume-compatible`.

## 6. Variants and options

```json
"options": {
  "docs":    { "type": "bool", "default": true, "description": "Install documentation" },
  "lang":    { "type": "enum", "values": ["english", "deutsch"], "default": "english" }
},
"variants": [
  { "id": "060", "description": "68060 build", "when": { "cpu": ["68060"] } },
  { "id": "020", "description": "68020+ build", "when": { "cpu_feature": "isa020" } },
  { "id": "000", "description": "Generic 68000 build" }
]
```

* Option types: `bool`, `enum`, `string` (string values are restricted to
  `[A-Za-z0-9._-]{0,64}` because they may be substituted into paths).
* Every option has a `default` of its type (an `enum` default is one of its
  `values`). Option names match `[a-z0-9_-]{1,32}` and do not start with `x-`
  (keys starting with `x-` in `options` are extension keys, §1) (D-020).
* Users set options with `--set name=value`. Unknown option names are errors.
* **Variant selection** is deterministic: the first variant in declaration order
  whose `when` is true (absent `when` = true). `--variant <id>` overrides the
  choice but only if that variant's `when` is true, unless
  `--assume-compatible` is also given. A package without `variants` has the
  implicit variant `default`.
* The selected variant and options are recorded in the installed package record
  and reused on upgrade unless changed explicitly.

## 7. Sources

```json
"sources": [
  {
    "id": "main",
    "kind": "url",
    "urls": ["http://aminet.net/util/arc/foo.lha", "http://de.aminet.net/util/arc/foo.lha"],
    "filename": "foo.lha",
    "size": 123456,
    "sha256": "<64 lowercase hex>",
    "archive": "lha",
    "when": { "variant": "020" }
  }
]
```

| Field | Meaning |
|---|---|
| `id` | `[a-z0-9_-]{1,32}`, unique in the manifest; referenced by install steps |
| `kind` | `url`, `repo`, `user`, `none` |
| `urls` | (`url`) one or more mirrors (`http://`, `https://`, `ftp://`). All mirrors MUST serve identical bytes. |
| `path` | (`repo`) path relative to the repository base, normally `artifacts/<aa>/<sha256>` |
| `filename` | Original file name (display, cache, inventory matching) |
| `size` | Byte size. Required for `url`/`repo`. |
| `sha256` | Required for `url` and `repo`. Lowercase hex. |
| `archive` | `lha`, `zip`, `file` (single file, not an archive), `dir` (only for `user`) |
| `match` | (`user`) matching rules, see SPEC-005 §5 and SPEC-006 §5 |
| `when` | Optional condition |

`user` sources are supplied by the user (owned game data, commercial software,
original media). They never carry URLs. `none` is a placeholder used by
metapackages and externals and is equivalent to omitting `sources`.

A source with a `when` that evaluates false is not fetched and steps referencing
it are an error unless they have the same or a stronger `when` (repository
tools check this conservatively: every step referencing a conditional source
MUST carry a `when` that is textually identical or an `all` containing it).

## 8. Probes (external component detection)

```json
"probes": [
  { "file": "LIBS:bsdsocket.library", "version": ">= 4.0" },
  { "resident_library": "bsdsocket.library", "version": ">= 4.0" },
  { "file": "C:WHDLoad", "sha256": ["<hex>", "<hex>"] },
  { "rom": "kick40068.A1200", "sha256": ["<hex>"] }
]
```

A component is detected when **any** probe succeeds. Probe kinds:

* `file` — the path exists; optional `version` is checked against the file's
  `$VER:` string (first `$VER:` occurrence in the first 256 KiB; the version is
  the first token matching `\d+\.\d+`); optional `sha256` lists acceptable digests.
* `resident_library` — the library is already in exec's library list (checked
  without opening it, i.e. without running its code); optional version compares
  `lib_Version.lib_Revision`.
* `rom` — a Kickstart image with that name exists in the configured ROM path
  (`ROMDIR` setting, default `DEVS:Kickstarts/`) with one of the listed digests.

Probes MUST NOT execute any program. The detected version (if any) is used to
check dependency constraints; a probe without version information satisfies only
unversioned constraints.

## 9. Install recipes

`install` is an ordered array of steps. Each step is an object with `op` and
op-specific fields, plus optional `when` (condition) and `optional: true`
(failure of an *optional* step's source path lookup produces a warning instead
of an error; it never relaxes conflict rules).

### 9.1 Paths

**Source paths** (`from`) are relative paths inside a source's extracted tree:

```
source-path = segment *( "/" segment )
segment     = 1*( any byte except NUL, "/", ":" ); not "." or ".."
```

For `copy_tree` and `copy_glob` only, `from` may also be exactly `.`, meaning
the root of the source's extracted tree (archives without a top-level
directory; DECISIONS D-029).

Matching of source paths is case-insensitive (ASCII), mirroring AmigaDOS.
Ambiguous matches (two archive entries differing only in case) are an error.

**Destination paths** (`to`, `path`) are:

```
destination = root [ segment *( "/" segment ) ]
root        = assign ":" | "${" logical "}" [ "/" ]
assign      = "C" | "LIBS" | "DEVS" | "L" | "S" | "ENVARC" | "HELP" | "FONTS" | "LOCALE"
logical     = "APPDIR" | "GAMESDIR" | "DATADIR" | "DOCDIR" | "DEVDIR"
```

Assign names are case-insensitive. A destination MUST NOT contain a leading `/`
(AmigaDOS parent reference), an empty segment (`//`), a second `:` or a segment
`.`/`..`. User-specific device or volume names (`DH0:`, `Work:`) are never valid
in a manifest; logical destinations are mapped to real locations by the user's
configuration (`APPDIR=Work:Programs`, …).

Variables may be used inside segments: `${PKGNAME}`, `${VERSION}`,
`${VARIANT}`, `${OPT:<name>}`. After substitution the result must still satisfy
the grammar. Unknown variables are errors. Variable references are recognised
*before* the segment grammar is applied, so the `:` inside `${OPT:<name>}` is
part of the reference, not a forbidden segment character; `<name>` must be a
declared option of type `enum` or `string` (D-019).

### 9.2 Operations

Every operation produces a set of **desired resources** (files and directories);
ownership, conflict and rollback rules are those of SPEC-003 §5 and SPEC-004 §6
and apply uniformly. Parent directories of every destination are created as
needed and recorded as `dir` resources with origin `created` (or `preexisting`).

| op | Fields | Effect |
|---|---|---|
| `copy` | `source`, `from`, `to` | Copy one file. If `to` ends with `/` or `:` (or is a bare logical root) the file name of `from` is appended. |
| `copy_tree` | `source`, `from`, `to`, `exclude` (optional list of patterns) | Recursively copy the directory `from` into `to` (the contents, not the directory itself). |
| `copy_glob` | `source`, `from` (directory), `pattern`, `to` | Copy files directly inside `from` whose names match `pattern` (non-recursive). |
| `mkdir` | `path` | Ensure a directory exists. |
| `set_protection` | `path`, `protection` | Set AmigaDOS protection bits on a file this package installs. `protection` is a string of flags from `hsparwed` — present flags set; the RWED group follows AmigaDOS semantics (absent = protected). |
| `set_comment` | `path`, `comment` | Set the file comment (≤ 79 bytes) on a file this package installs. |
| `install_config` | `source`, `from`, `to`, `policy` | Install a configuration file. `policy`: `replace-unmodified` (default), `keep`, `alongside`. See SPEC-003 §6. |
| `remove_owned` | `path` | Remove a resource *previously owned by this package* (from an older release or adoption). If the resource is not owned by this package the step is a no-op. Never removes unmanaged files. |

**Patterns** (`pattern`, `exclude`) are a deliberately small subset of AmigaDOS
patterns: `#?` and `*` match any sequence, `?` matches one character; matching is
case-insensitive. Other AmigaDOS pattern metacharacters (`(`, `|`, `~`, `[`, `%`,
`'`) are rejected so the semantics are identical on all hosts.

`set_protection` and `set_comment` MUST name a file produced by an earlier step
of the same recipe. The resulting metadata becomes part of that file's desired
state (they are not separate resources).

### 9.3 Reserved operations

The following names are reserved for future format revisions and MUST be
rejected by format-1 implementations: `create_assign`, `add_path`,
`startup_entry`, `set_tooltype`, `patch`, `whdload_install`, `run`, `script`.

There are no executable hooks in format 1.

## 10. Game metadata

Packages of `kind: "game"` carry a `game` object, specified in SPEC-006.

## 11. Example

```json
{
  "format": 1,
  "id": "hello-tool",
  "name": "Hello Tool",
  "version": "1.2",
  "revision": 1,
  "summary": "Prints a friendly greeting",
  "categories": ["utilities/cli"],
  "license": { "name": "Public Domain", "redistributable": true },
  "depends": ["hellolib >= 1.0"],
  "requires": { "os": ">= 37" },
  "options": { "docs": { "type": "bool", "default": true } },
  "sources": [{
    "id": "main", "kind": "url",
    "urls": ["http://example.org/hello-tool-1.2.lha"],
    "filename": "hello-tool-1.2.lha", "size": 2048,
    "sha256": "…", "archive": "lha"
  }],
  "install": [
    { "op": "copy", "source": "main", "from": "HelloTool/C/Hello", "to": "C:" },
    { "op": "set_protection", "path": "C:Hello", "protection": "rwed" },
    { "op": "copy_tree", "source": "main", "from": "HelloTool/Docs",
      "to": "${DOCDIR}/HelloTool", "when": { "option": "docs", "equals": true } },
    { "op": "install_config", "source": "main", "from": "HelloTool/hello.prefs",
      "to": "ENVARC:hello.prefs", "policy": "replace-unmodified" }
  ]
}
```
