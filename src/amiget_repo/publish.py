# SPDX-License-Identifier: GPL-3.0-or-later
"""Verification of a built repository tree, publication to a static directory, serving."""

from __future__ import annotations

import filecmp
import functools
import hashlib
import http.server
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .agix import read_agix
from .canonjson import JsonError, loads_strict
from .manifest import validate_manifest
from .release import (
    ReleaseError,
    SequenceCheck,
    check_sequence,
    key_id,
    parse_release,
    verify_signatures,
)

__all__ = ["PublishError", "VerifyReport", "publish", "serve", "verify_repository"]


class PublishError(Exception):
    pass


@dataclass
class VerifyReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    repository: str = ""
    sequence: int = 0
    signed_by: list[str] = field(default_factory=list)
    packages: int = 0
    versions: int = 0
    sequence_status: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def verify_repository(
    root: Path,
    trusted_keys: list[bytes] | None = None,
    expected_repository: str | None = None,
    last_sequence: int | None = None,
    last_index_sha256: str | None = None,
    check_manifests: bool = True,
) -> VerifyReport:
    rep = VerifyReport()
    rel_path = root / "release"
    if not rel_path.is_file():
        rep.errors.append("release not found")
        return rep
    rel_bytes = rel_path.read_bytes()
    try:
        rel = parse_release(rel_bytes)
    except ReleaseError as e:
        rep.errors.append(f"release: {e}")
        return rep
    rep.repository, rep.sequence = rel.repository, rel.sequence
    if expected_repository and rel.repository != expected_repository:
        rep.errors.append(f"release is for {rel.repository}, expected {expected_repository}")
    if trusted_keys is not None:
        sig_path = root / "release.sig"
        if not sig_path.is_file():
            rep.errors.append("release.sig not found")
        else:
            try:
                rep.signed_by = verify_signatures(rel_bytes, sig_path.read_bytes(), trusted_keys)
            except ReleaseError as e:
                rep.errors.append(f"release.sig: {e}")
            else:
                if not rep.signed_by:
                    ids = ", ".join(key_id(k) for k in trusted_keys)
                    rep.errors.append(f"no valid signature by a trusted key ({ids})")
    else:
        rep.warnings.append("no trusted key given: signatures not checked")
    rep.sequence_status = check_sequence(rel, last_sequence, last_index_sha256)
    if rep.sequence_status in (SequenceCheck.ROLLBACK_REJECTED, SequenceCheck.EQUIVOCATION):
        rep.errors.append(f"sequence check: {rep.sequence_status}")
    index_path = root / rel.index
    if not index_path.is_file():
        rep.errors.append(f"index {rel.index} not found")
        return rep
    index = index_path.read_bytes()
    if len(index) != rel.index_size:
        rep.errors.append(f"index size {len(index)} != release index-size {rel.index_size}")
    if hashlib.sha256(index).hexdigest() != rel.index_sha256:
        rep.errors.append("index SHA-256 does not match the release")
        return rep
    try:
        idx = read_agix(index)
    except Exception as e:
        rep.errors.append(f"index invalid: {e}")
        return rep
    meta = idx.meta_dict()
    if meta.get("repository") != rel.repository or meta.get("sequence") != str(rel.sequence):
        rep.errors.append("index META repository/sequence differ from the release")
    rep.packages = idx.count("PKGS")
    rep.versions = idx.count("VERS")
    for p in idx.packages():
        for vi in range(p.first_version, p.first_version + p.version_count):
            v = idx.version(vi)
            mpath = root / (v.manifest_path or "")
            if not v.manifest_path or not mpath.is_file():
                rep.errors.append(f"{p.id}: manifest {v.manifest_path} missing")
                continue
            data = mpath.read_bytes()
            if len(data) != v.manifest_size or hashlib.sha256(data).digest() != v.manifest_sha256:
                rep.errors.append(f"{p.id}: manifest {v.manifest_path} size/digest mismatch")
                continue
            if not check_manifests:
                continue
            try:
                obj = loads_strict(data)
            except JsonError as e:
                rep.errors.append(f"{v.manifest_path}: {e}")
                continue
            res = validate_manifest(obj)
            for e in res.errors:
                rep.errors.append(f"{v.manifest_path}: {e}")
            if (
                obj.get("id") != p.id
                or obj.get("revision") != v.revision
                or obj.get("version") != v.upstream
            ):
                rep.errors.append(f"{v.manifest_path}: identity differs from the index record")
            for s in obj.get("sources") or []:
                if s.get("kind") == "repo":
                    art = root / s["path"]
                    if not art.is_file():
                        rep.errors.append(f"{p.id}: artifact {s['path']} missing")
                    elif hashlib.sha256(art.read_bytes()).hexdigest() != s["sha256"]:
                        rep.errors.append(f"{p.id}: artifact {s['path']} digest mismatch")
    return rep


def publish(src: Path, dest: Path, trusted_keys: list[bytes] | None = None) -> list[str]:
    """Copy a built repository into a static publication directory.

    Existing snapshots and artifacts are never modified (a differing file is an
    error); ``release``/``release.sig`` are replaced last and atomically so that a
    client never sees a release whose index is missing. Never touches anything
    outside ``dest``.
    """
    rep = verify_repository(src, trusted_keys)
    if not rep.ok:
        raise PublishError("source repository does not verify: " + "; ".join(rep.errors[:5]))
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for sub in ("artifacts", "snapshots", "keys"):
        base = src / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                raise PublishError(f"refusing to publish symlink {path}")
            if not path.is_file() or path.name.startswith("."):
                continue
            rel = path.relative_to(src)
            target = dest / rel
            if target.exists():
                if sub == "keys":
                    if not filecmp.cmp(path, target, shallow=False):
                        shutil.copyfile(path, target)
                        copied.append(str(rel))
                    continue
                if not filecmp.cmp(path, target, shallow=False):
                    raise PublishError(
                        f"{rel} exists in the publication directory with different content"
                    )
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.tmp")
            shutil.copyfile(path, tmp)
            os.replace(tmp, target)
            copied.append(str(rel))
    # Signature first would let a client see a new sig with an old release; write the
    # release and signature via temporary names, then rename sig and release back to back.
    for name in ("release.sig", "release"):
        s = src / name
        t = dest / name
        if s.is_file():
            tmp = dest / f".{name}.tmp"
            shutil.copyfile(s, tmp)
            os.replace(tmp, t)
            copied.append(name)
        elif name == "release.sig" and t.exists():
            t.unlink()
    return copied


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        print(f"{self.address_string()} {format % args}", flush=True)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def serve(directory: Path, host: str = "127.0.0.1", port: int = 8080) -> None:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    with http.server.ThreadingHTTPServer((host, port), handler) as httpd:
        print(
            f"serving {directory} on http://{host}:{httpd.server_address[1]}/ (Ctrl-C to stop)",
            flush=True,
        )
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
