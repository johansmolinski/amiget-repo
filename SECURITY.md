# Security policy

## Signing keys

* Releases are signed with Ed25519 (RFC 8032, `cryptography`/OpenSSL). Only the
  `release` file is signed; everything else is bound to it by SHA-256 (SPEC-002 §3, §4).
* `amiget-repo keygen` writes private keys **outside the repository** by default
  (`~/.config/amiget-repo/keys/<name>.key`, directory 0700, file 0600) and refuses to
  overwrite an existing key. The file holds `ed25519-seed:<64 hex>` (D-028).
  `.gitignore` excludes `*.key`.
* `build` never signs implicitly. Development builds may use `--sign-with`; production
  signing is the separate, explicit `amiget-repo sign <dir> --key <path>` step,
  ideally on an offline machine, after `verify` of the unsigned build.
* Dev and production keys must be different. Clients trust keys only through explicit
  configuration (`--key ed25519:<hex>`); files under `keys/` in a repository are
  informational and never trusted automatically.
* Key replacement uses rotation statements (SPEC-002 §4.3). A key cannot revoke itself
  and add a replacement unless a second trusted key co-signs.
* The seeds in `specs/vectors/crypto.txt` and the key in `specs/vectors/release/` are
  **TEST-ONLY and public**. Never trust them outside test suites.
* Rollback: clients reject lower sequences (`ROLLBACK_REJECTED`) and an equal sequence
  with a different index (equivocation). Freeze and first-contact replay attacks are
  documented limitations (SPEC-002 §4.4).

## Untrusted input

Archives, downloaded web pages, readmes and imported metadata are untrusted data:

* The LHA/ZIP readers are pure Python and operate in memory with limits (archive
  256 MiB, entry 64 MiB, total expansion 512 MiB, 65 536 entries by default).
  Compressed streams are bounded by the declared size; CRC-16/CRC-32 are verified;
  unsupported methods are rejected explicitly.
* Member paths are classified, not trusted: absolute, AmigaDOS volume (`vol:`),
  `..`, AmigaDOS parent (`//`, leading `/`) and control characters are flagged.
  `inspect-archive` never writes to disk; `safe_extract` writes only into an empty
  caller-provided directory, skips flagged paths and never follows links.
* Importers fetch politely (robots.txt incl. wildcards, ≥ 1 s delay, one connection,
  generic User-Agent `amiget-repo/<version> (+https://amiget.org)`) and cache
  responses in a gitignored directory. Imported text is never executed or interpreted
  as instructions; generated manifests are drafts/discovered and never installable
  without human review.
* Manifests are parsed strictly (duplicate keys, depth, size, unknown keys/ops rejected).

## Copyright policy

* The official repository distributes **no commercial game data and no Kickstart
  ROMs**, and no files whose redistribution terms are unknown. Game data and ROMs are
  supplied by users; the repository publishes only names, sizes and SHA-256 digests
  (facts) for verification.
* Upstream archives are referenced by URL + SHA-256. `repo`-hosted artifacts require
  `license.redistributable: true`; the build refuses otherwise.
* WHDLoad installs are referenced at whdload.de; they are not mirrored and, because
  whdload.de's robots.txt disallows `/*.lha$`, not downloaded by the importer.
* Third-party databases (Hall of Light, Lemon Amiga, Amiberry data) are not scraped or
  redistributed until their terms are evaluated (`docs/data-sources.md`).
* All test data in this repository is synthetic and CC0. The `whdload` package of the
  test repository is a synthetic stand-in, not WHDLoad.

## Reporting a vulnerability

Please report security problems privately to the project maintainers (use the
repository host's private security advisory feature) rather than in public issues.
