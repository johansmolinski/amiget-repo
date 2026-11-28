# SPDX-License-Identifier: GPL-3.0-or-later
"""``amiget-repo`` command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from . import __version__

DEFAULT_KEY_DIR = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "amiget-repo" / "keys"
)

EPILOG = """\
Typical development workflow:
  amiget-repo keygen --name dev                      # private key in ~/.config/amiget-repo/keys/
  amiget-repo validate                               # schema + semantic validation of packages/
  amiget-repo build --out out/repo                   # unsigned build (snapshot, index, release)
  amiget-repo sign out/repo --key ~/.config/amiget-repo/keys/dev.key
  amiget-repo verify out/repo --key ed25519:<hex>
  amiget-repo serve out/repo                         # http://127.0.0.1:8080/

See README.md for the end-to-end test repository (`amiget-repo testrepo`).
"""


def _parse_created(s: str | None) -> datetime | None:
    if not s:
        return None
    from .release import parse_timestamp

    return parse_timestamp(s)


def _keys_from_args(keys: list[str] | None, key_files: list[str] | None) -> list[bytes] | None:
    from .release import load_public_key_text, parse_public_key

    out: list[bytes] = []
    for k in keys or []:
        out.append(parse_public_key(k))
    for f in key_files or []:
        out.append(load_public_key_text(Path(f)))
    return out or None


def cmd_init(a: argparse.Namespace) -> int:
    root = Path(a.root)
    cfg = root / "amiget-repo.json"
    if cfg.exists() and not a.force:
        print(f"{cfg} already exists", file=sys.stderr)
        return 1
    root.mkdir(parents=True, exist_ok=True)
    (root / "packages").mkdir(exist_ok=True)
    (root / "artifacts").mkdir(exist_ok=True)
    cfg.write_text(
        json.dumps(
            {
                "format": 1,
                "repository": a.repository,
                "title": a.title,
                "packages": "packages",
                "artifacts": "artifacts",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    gi = root / ".gitignore"
    if not gi.exists():
        gi.write_text("/out/\n/.cache/\n/imports/\n*.key\n", encoding="utf-8")
    print(f"initialised repository {a.repository} in {root}")
    return 0


def _validate_paths(paths: list[str], lint: bool, strict: bool) -> int:
    from .build import load_definitions
    from .manifest import validate_manifest, validate_manifest_file

    files: list[Path] = []
    defs_data: dict[Path, object] = {}
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            for d in load_definitions(pp):
                files.append(d.path)
                defs_data[d.path] = d.data if d.load_error is None else d.load_error
        else:
            files.append(pp)
    n_err = n_warn = 0
    for f in files:
        if f in defs_data:
            data = defs_data[f]
            if isinstance(data, str):
                print(f"{f}: error: {data}")
                n_err += 1
                continue
            res = validate_manifest(data)
        else:
            _, res = validate_manifest_file(f)
        for e in res.errors:
            print(f"{f}: {e}")
        n_err += len(res.errors)
        if lint:
            for w in res.warnings:
                print(f"{f}: {w}")
            n_warn += len(res.warnings)
    print(
        f"{len(files)} manifest(s): {n_err} error(s)" + (f", {n_warn} warning(s)" if lint else "")
    )
    if n_err or (strict and n_warn):
        return 1
    return 0


def cmd_validate(a: argparse.Namespace) -> int:
    paths = a.paths or [str(Path(a.root) / "packages")]
    return _validate_paths(paths, lint=False, strict=False)


def cmd_lint(a: argparse.Namespace) -> int:
    paths = a.paths or [str(Path(a.root) / "packages")]
    return _validate_paths(paths, lint=True, strict=a.strict)


def cmd_build(a: argparse.Namespace) -> int:
    from .build import BuildError, BuildOptions, build_repository, load_config
    from .release import load_private_key

    try:
        cfg = load_config(Path(a.root))
    except BuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    opts = BuildOptions(
        out=Path(a.out),
        sequence=a.sequence,
        created=_parse_created(a.created),
        include_drafts=a.include_drafts,
        verify_sources=a.verify_sources,
        cache_dir=Path(a.cache) if a.cache else None,
        mirror_dirs=[Path(m) for m in a.mirror_dir or []],
        previous=Path(a.previous) if a.previous else None,
        sign_with=[load_private_key(Path(k)) for k in a.sign_with or []],
        valid_days=a.valid_days,
        strict_deps=a.strict_deps,
        dry_run=a.dry_run,
    )
    r = build_repository(cfg, opts)
    for w in r.warnings:
        print(f"warning: {w}")
    for x in r.excluded:
        print(f"excluded: {x}")
    for e in r.errors:
        print(f"error: {e}")
    if not r.ok:
        print("build FAILED")
        return 1
    print(
        f"built {cfg.repository} sequence {r.sequence}: {r.packages} packages, {r.releases} releases, "
        f"index {r.index_size} bytes sha256 {r.index_sha256}"
        + (" (dry run)" if a.dry_run else f" -> {opts.out}")
    )
    if r.signed_by:
        print(f"signed by {', '.join(r.signed_by)}")
    elif not a.dry_run:
        print("release is UNSIGNED; run 'amiget-repo sign' before publishing")
    return 0


def cmd_keygen(a: argparse.Namespace) -> int:
    from .release import generate_key, write_private_key

    path = Path(a.out) if a.out else DEFAULT_KEY_DIR / f"{a.name}.key"
    key = generate_key()
    try:
        write_private_key(key, path, overwrite=a.force)
    except FileExistsError:
        print(f"error: {path} exists (use --force to overwrite)", file=sys.stderr)
        return 1
    print(f"private key: {path} (mode 0600, keep it secret, never commit it)")
    print(f"key id:      {key.key_id}")
    print(f"public key:  {key.public_text()}")
    if a.public_out:
        Path(a.public_out).write_text(key.public_text() + "\n", encoding="ascii")
        print(f"public key written to {a.public_out}")
    return 0


def cmd_sign(a: argparse.Namespace) -> int:
    from .build import write_public_keys
    from .release import (
        format_signatures,
        load_private_key,
        parse_release,
        parse_signatures,
    )

    root = Path(a.repo)
    rel_bytes = (root / "release").read_bytes()
    parse_release(rel_bytes)
    keys = [load_private_key(Path(k)) for k in a.key]
    sigs: list[tuple[str, bytes]] = []
    sig_path = root / "release.sig"
    if a.append and sig_path.is_file():
        sigs = [
            s
            for s in parse_signatures(sig_path.read_bytes())
            if s[0] not in {k.key_id for k in keys}
        ]
    sigs += [(k.key_id, k.sign(rel_bytes)) for k in keys]
    tmp = sig_path.with_name(".release.sig.tmp")
    tmp.write_bytes(format_signatures(sigs))
    os.replace(tmp, sig_path)
    write_public_keys(root, keys)
    for k in keys:
        print(f"signed {root / 'release'} with {k.key_id} ({k.public_text()})")
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    from .publish import verify_repository

    keys = _keys_from_args(a.key, a.key_file)
    rep = verify_repository(
        Path(a.repo),
        keys,
        expected_repository=a.repository,
        last_sequence=a.last_sequence,
        last_index_sha256=a.last_index_sha256,
    )
    for w in rep.warnings:
        print(f"warning: {w}")
    for e in rep.errors:
        print(f"error: {e}")
    print(
        f"{rep.repository or '?'} sequence {rep.sequence}: {rep.packages} packages, {rep.versions} versions; "
        f"signed by {', '.join(rep.signed_by) or 'nobody checked'}; sequence check {rep.sequence_status}"
    )
    print("OK" if rep.ok else "FAILED")
    if keys is None and a.require_signature:
        return 1
    return 0 if rep.ok else 1


def cmd_publish(a: argparse.Namespace) -> int:
    from .publish import PublishError, publish

    keys = _keys_from_args(a.key, a.key_file)
    try:
        copied = publish(Path(a.src), Path(a.dest), keys)
    except PublishError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"published {len(copied)} file(s) to {a.dest}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .publish import serve

    if a.bind not in ("127.0.0.1", "localhost", "::1") and not a.allow_remote:
        print("refusing to bind to a non-loopback address without --allow-remote", file=sys.stderr)
        return 2
    serve(Path(a.directory), a.bind, a.port)
    return 0


def cmd_agix_dump(a: argparse.Namespace) -> int:
    from .agix import dump, validate_agix

    data = Path(a.index).read_bytes()
    idx, errors = validate_agix(data, strict=not a.lenient)
    if errors or idx is None:
        for e in errors:
            print(f"error: {e}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(dump(idx).encode("utf-8"))
    return 0


def cmd_inspect_archive(a: argparse.Namespace) -> int:
    from .archive.inspect import ArchiveError, inspect_archive

    p = Path(a.archive)
    try:
        res = inspect_archive(p.read_bytes(), p.name)
    except ArchiveError as e:
        print(json.dumps({"error": str(e), "filename": p.name}), file=sys.stdout)
        return 1
    if not a.with_tree:
        res.pop("tree", None)
    print(json.dumps(res, indent=2 if not a.compact else None, ensure_ascii=False, sort_keys=False))
    return 0


def cmd_import_aminet(a: argparse.Namespace) -> int:
    from .importers.aminet import run_import

    return run_import(a)


def cmd_import_whdload(a: argparse.Namespace) -> int:
    from .importers.whdload import run_import

    return run_import(a)


def cmd_gen_vectors(a: argparse.Namespace) -> int:
    from .vectors import generate_vectors

    out = Path(a.out) if a.out else Path(a.root) / "specs" / "vectors"
    for p in generate_vectors(out):
        print(p)
    return 0


def cmd_testrepo(a: argparse.Namespace) -> int:
    from .testrepo import generate_testrepo

    t = generate_testrepo(Path(a.out), a.base_url, force=a.force)
    print(f"test repository written to {t.root}")
    print(
        f"  {len(t.manifests)} package definitions, {len(t.archives)} upstream archives, "
        f"{len(t.user_archives)} user archives"
    )
    print(f"next: amiget-repo build --root {t.root} --out {t.root / 'repo'} --sign-with <key>")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="amiget-repo",
        description="Repository tools for amiget, a package manager for classic AmigaOS.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"amiget-repo {__version__}")
    p.add_argument(
        "--root",
        default=".",
        help="repository source root containing amiget-repo.json (default: .)",
    )
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    s = sub.add_parser("init", help="create amiget-repo.json and the directory skeleton")
    s.add_argument("--repository", required=True, help="repository identity, e.g. org.amiget.main")
    s.add_argument("--title", default=None)
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser(
        "validate", help="schema + semantic validation of manifests (files or directories)"
    )
    s.add_argument("paths", nargs="*")
    s.set_defaults(func=cmd_validate)

    s = sub.add_parser(
        "lint", help="validate and also report warnings (unknown genres, missing quality, ...)"
    )
    s.add_argument("paths", nargs="*")
    s.add_argument("--strict", action="store_true", help="exit non-zero on warnings")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser(
        "build",
        help="build an immutable snapshot, AGIX index and release",
        description="Pipeline: definitions -> schema/semantic validation -> dependency check -> "
        "source verification -> AGIX -> snapshot -> release [-> signature]. Signing happens only "
        "with --sign-with; otherwise use the separate 'sign' command.",
    )
    s.add_argument(
        "--out", required=True, help="output repository directory (previous snapshots are kept)"
    )
    s.add_argument("--sequence", type=int, help="sequence number (default: previous + 1)")
    s.add_argument(
        "--created",
        help="creation timestamp YYYY-MM-DDTHH:MM:SSZ (default: SOURCE_DATE_EPOCH or now)",
    )
    s.add_argument(
        "--include-drafts",
        action="store_true",
        help="also publish quality below 'tested' (dev repos only)",
    )
    s.add_argument(
        "--verify-sources",
        action="store_true",
        help="download/cached-check every url source (size+sha256)",
    )
    s.add_argument("--cache", help="download cache directory (default: <root>/.cache)")
    s.add_argument(
        "--mirror-dir", action="append", help="local directory searched for source files by name"
    )
    s.add_argument(
        "--previous", help="published repository to check immutability against (default: --out)"
    )
    s.add_argument(
        "--sign-with",
        action="append",
        metavar="KEYFILE",
        help="sign the release with this private key",
    )
    s.add_argument("--valid-days", type=int, help="write valid-until = created + N days")
    s.add_argument(
        "--strict-deps",
        action="store_true",
        help="unsatisfiable 'depends' are errors, not warnings",
    )
    s.add_argument("--dry-run", action="store_true", help="validate and compile but write nothing")
    s.set_defaults(func=cmd_build)

    s = sub.add_parser(
        "keygen", help="generate an Ed25519 signing key (private key stored outside the repo)"
    )
    s.add_argument(
        "--name", default="dev", help=f"key name; stored as {DEFAULT_KEY_DIR}/<name>.key"
    )
    s.add_argument("--out", help="explicit private key path")
    s.add_argument("--public-out", help="also write the public key (ed25519:<hex>) to this file")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_keygen)

    s = sub.add_parser("sign", help="sign <repo>/release, writing release.sig and keys/<keyid>.pub")
    s.add_argument("repo")
    s.add_argument("--key", required=True, action="append", help="private key file (repeatable)")
    s.add_argument(
        "--append", action="store_true", help="keep existing signature lines of other keys"
    )
    s.set_defaults(func=cmd_sign)

    s = sub.add_parser(
        "verify", help="verify a built repository: signature, hashes, index, manifests"
    )
    s.add_argument("repo")
    s.add_argument("--key", action="append", help="trusted public key ed25519:<hex> (repeatable)")
    s.add_argument("--key-file", action="append", help="file containing a trusted public key")
    s.add_argument("--repository", help="expected repository identity")
    s.add_argument("--last-sequence", type=int, help="simulate a client's last accepted sequence")
    s.add_argument("--last-index-sha256", help="index digest accepted with --last-sequence")
    s.add_argument("--require-signature", action="store_true", help="fail when no key is given")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser(
        "publish", help="copy a built repository into a static publication directory"
    )
    s.add_argument("src")
    s.add_argument("dest")
    s.add_argument("--key", action="append", help="require a valid signature by this public key")
    s.add_argument("--key-file", action="append")
    s.set_defaults(func=cmd_publish)

    s = sub.add_parser("serve", help="serve a directory over HTTP (default 127.0.0.1:8080)")
    s.add_argument("directory")
    s.add_argument("--bind", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument(
        "--allow-remote", action="store_true", help="permit binding to non-loopback addresses"
    )
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser(
        "agix-dump",
        help="validate an AGIX index and print the canonical text dump (SPEC-002 App. A)",
    )
    s.add_argument("index")
    s.add_argument(
        "--lenient", action="store_true", help="only the client-side checks of SPEC-002 6.11"
    )
    s.set_defaults(func=cmd_agix_dump)

    s = sub.add_parser(
        "inspect-archive", help="inspect an LHA/ZIP archive (JSON for recipe generation)"
    )
    s.add_argument("archive")
    s.add_argument("--with-tree", action="store_true", help="include the nested directory tree")
    s.add_argument("--compact", action="store_true")
    s.set_defaults(func=cmd_inspect_archive)

    s = sub.add_parser("import-aminet", help="draft manifests from Aminet readmes / index listings")
    s.add_argument(
        "paths",
        nargs="*",
        help="Aminet paths like util/arc/lha.lha (or local .readme files with --local)",
    )
    s.add_argument(
        "--recent", action="store_true", help="list packages from the Aminet RECENT file"
    )
    s.add_argument("--index-file", help="parse a local copy of an Aminet INDEX/RECENT file")
    s.add_argument("--local", action="store_true", help="paths are local .readme files")
    s.add_argument(
        "--download",
        action="store_true",
        help="download the selected archives (sha256, size, inspection)",
    )
    s.add_argument("--out", default="imports/aminet", help="output directory for draft manifests")
    s.add_argument("--cache", default=".cache/http", help="HTTP cache directory")
    s.add_argument("--base-url", default="https://aminet.net", help="Aminet mirror")
    s.add_argument("--delay", type=float, default=1.5, help="seconds between requests (>= 1)")
    s.set_defaults(func=cmd_import_aminet)

    s = sub.add_parser(
        "import-whdload", help="import the whdload.de install catalogue as game: metadata"
    )
    s.add_argument(
        "--out", default=None, help="output directory (default: <root>/packages/games/_imported)"
    )
    s.add_argument("--cache", default=".cache/http", help="HTTP cache directory")
    s.add_argument("--base-url", default="https://www.whdload.de", help="site base URL")
    s.add_argument("--delay", type=float, default=1.5, help="seconds between requests (>= 1)")
    s.add_argument(
        "--pages",
        nargs="*",
        help="only these listing pages (e.g. Z.html); default: all game listings",
    )
    s.add_argument("--from-dir", help="parse local copies of listing pages instead of fetching")
    s.add_argument(
        "--fetch-installs",
        nargs="+",
        metavar="NAME",
        help="download these install archives (if robots.txt allows)",
    )
    s.add_argument("--offline", action="store_true", help="use only the HTTP cache")
    s.set_defaults(func=cmd_import_whdload)

    s = sub.add_parser(
        "gen-vectors", help="regenerate specs/vectors (crypto, AGIX sample/malformed, release)"
    )
    s.add_argument("--out", help="vectors directory (default: <root>/specs/vectors)")
    s.set_defaults(func=cmd_gen_vectors)

    s = sub.add_parser(
        "testrepo", help="generate the deterministic synthetic end-to-end test repository"
    )
    s.add_argument("--out", required=True)
    s.add_argument(
        "--base-url",
        required=True,
        help="URL under which --out will be served (url sources use <base>/upstream/)",
    )
    s.add_argument("--force", action="store_true", help="regenerate into a non-empty directory")
    s.set_defaults(func=cmd_testrepo)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rc: int = args.func(args)
    except BrokenPipeError:
        return 1
    return rc


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
