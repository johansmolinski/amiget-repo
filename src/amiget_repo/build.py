# SPDX-License-Identifier: GPL-3.0-or-later
"""Repository build pipeline (definitions → validated, signed static repository)."""

from __future__ import annotations

import copy
import hashlib
import os
import shutil
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import __version__
from .agix import AgixRelease, read_agix, write_agix
from .canonjson import JsonError, canonical_bytes, load_strict
from .deps import match_constraint, parse_dependency, parse_provide
from .manifest import (
    Issue,
    Manifest,
    quality_rank,
    validate_manifest,
)
from .release import PrivateKey, Release, sign_release, utc_timestamp
from .version import compare_upstream

__all__ = [
    "BuildError",
    "BuildOptions",
    "BuildResult",
    "RepoConfig",
    "build_repository",
    "load_config",
    "load_definitions",
    "merge_overlay",
]

CONFIG_NAME = "amiget-repo.json"
USER_AGENT = f"amiget-repo/{__version__} (+https://amiget.org)"


class BuildError(Exception):
    def __init__(self, message: str, issues: list[Issue] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or []


@dataclass
class RepoConfig:
    root: Path
    repository: str
    title: str | None = None
    packages: str = "packages"
    artifacts: str = "artifacts"

    @property
    def packages_dir(self) -> Path:
        return self.root / self.packages

    @property
    def artifacts_dir(self) -> Path:
        return self.root / self.artifacts


def load_config(root: Path) -> RepoConfig:
    path = root / CONFIG_NAME
    if not path.is_file():
        raise BuildError(f"{path} not found (run 'amiget-repo init')")
    try:
        obj = load_strict(path)
    except JsonError as e:
        raise BuildError(f"{path}: {e}") from None
    if (
        not isinstance(obj, dict)
        or obj.get("format") != 1
        or not isinstance(obj.get("repository"), str)
    ):
        raise BuildError(f"{path}: needs format 1 and a repository identity")
    return RepoConfig(
        root=root,
        repository=obj["repository"],
        title=obj.get("title"),
        packages=obj.get("packages", "packages"),
        artifacts=obj.get("artifacts", "artifacts"),
    )


# --- definitions & overlays ------------------------------------------------------------


def merge_overlay(base: Any, overlay: Any) -> Any:
    """Field-by-field merge: objects merge recursively, ``null`` deletes, others replace."""
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = copy.deepcopy(base)
        for k, v in overlay.items():
            if v is None:
                out.pop(k, None)
            elif k in out:
                out[k] = merge_overlay(out[k], v)
            else:
                out[k] = copy.deepcopy(v)
        return out
    return copy.deepcopy(overlay)


@dataclass
class Definition:
    path: Path
    data: Any
    load_error: str | None = None
    overlay: Path | None = None


def load_definitions(packages_dir: Path) -> list[Definition]:
    """Load ``*.json`` package definitions, applying game overlays (SPEC-006 §11)."""
    defs: list[Definition] = []
    if not packages_dir.is_dir():
        return defs
    files = sorted(p for p in packages_dir.rglob("*.json") if p.is_file())
    imported_dir = packages_dir / "games" / "_imported"
    imported = {p.name: p for p in files if p.parent == imported_dir}
    overlays = {
        p.name: p for p in files if p.parent == packages_dir / "games" and p.name in imported
    }
    for p in files:
        if p in overlays.values():
            continue
        if "_imported" in p.relative_to(packages_dir).parts and p.parent != imported_dir:
            continue
        try:
            data = load_strict(p)
        except (JsonError, OSError) as e:
            defs.append(Definition(p, None, str(e)))
            continue
        ov = overlays.get(p.name) if p.parent == imported_dir else None
        if ov is not None:
            try:
                data = merge_overlay(data, load_strict(ov))
            except (JsonError, OSError) as e:
                defs.append(Definition(p, None, f"overlay {ov}: {e}", ov))
                continue
        defs.append(Definition(p, data, None, ov))
    return defs


# --- build ---------------------------------------------------------------------------------


@dataclass
class BuildOptions:
    out: Path
    sequence: int | None = None
    created: datetime | None = None
    include_drafts: bool = False
    verify_sources: bool = False
    cache_dir: Path | None = None
    mirror_dirs: list[Path] = field(default_factory=list)
    previous: Path | None = None
    sign_with: list[PrivateKey] = field(default_factory=list)
    valid_days: int | None = None
    strict_deps: bool = False
    dry_run: bool = False


@dataclass
class BuildResult:
    sequence: int = 0
    snapshot: str = ""
    index_sha256: str = ""
    index_size: int = 0
    releases: int = 0
    packages: int = 0
    excluded: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    out: Path | None = None
    signed_by: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def validate_definitions(
    cfg: RepoConfig, include_drafts: bool, result: BuildResult
) -> list[Manifest]:
    """Schema + semantic validation and the quality filter."""
    manifests: list[Manifest] = []
    for d in load_definitions(cfg.packages_dir):
        name = _rel(d.path, cfg.root)
        if d.load_error:
            result.errors.append(f"{name}: {d.load_error}")
            continue
        res = validate_manifest(d.data)
        quality = d.data.get("quality") if isinstance(d.data, dict) else None
        included = include_drafts or quality_rank(quality) >= quality_rank("tested")
        for w in res.warnings:
            result.warnings.append(f"{name}: {w}")
        if not included:
            result.excluded.append(f"{name} (quality {quality or 'unset'})")
            for e in res.errors:
                result.warnings.append(f"{name} (excluded): {e}")
            continue
        if res.errors:
            for e in res.errors:
                result.errors.append(f"{name}: {e}")
            continue
        manifests.append(Manifest(d.data, name))
    return manifests


def check_identities(manifests: list[Manifest], result: BuildResult) -> None:
    seen: dict[tuple[str, int, str, int], str] = {}
    by_pkg: dict[str, list[Manifest]] = {}
    for m in manifests:
        key = m.identity()
        if key in seen:
            result.errors.append(
                f"{m.origin}: duplicate release {m.id} {m.version.text()} (also {seen[key]})"
            )
            continue
        seen[key] = m.origin
        by_pkg.setdefault(m.id, []).append(m)
    for pid, ms in by_pkg.items():
        for i, a in enumerate(ms):
            for b in ms[i + 1 :]:
                if (
                    a.epoch == b.epoch
                    and a.upstream != b.upstream
                    and compare_upstream(a.upstream, b.upstream) == 0
                ):
                    result.errors.append(
                        f"{pid}: versions {a.upstream!r} ({a.origin}) and {b.upstream!r} ({b.origin}) compare equal"
                    )
        kinds = {m.kind for m in ms}
        if len(kinds) > 1:
            result.warnings.append(f"{pid}: releases disagree on kind {sorted(kinds)}")


def check_dependencies(manifests: list[Manifest], result: BuildResult, strict: bool) -> None:
    """Every required target must be resolvable by some package or provide in the repo."""
    versions: dict[str, list[Manifest]] = {}
    provides: dict[str, list[tuple[Manifest, str | None]]] = {}
    for m in manifests:
        versions.setdefault(m.id, []).append(m)
        for p_s in m.data.get("provides") or []:
            p = parse_provide(p_s)
            provides.setdefault(p.target, []).append((m, p.text))
    for m in manifests:
        for fld in ("depends", "recommends"):
            for dep_s in m.data.get(fld) or []:
                dep = parse_dependency(dep_s)
                ok = False
                for alt in dep.alternatives:
                    for cand in versions.get(alt.target, []):
                        if all(match_constraint(cand.version, c) for c in alt.constraints):
                            ok = True
                    for _prov_m, pver in provides.get(alt.target, []):
                        if not alt.constraints:
                            ok = True
                        elif pver is not None and all(
                            match_constraint(pver, c) for c in alt.constraints
                        ):
                            ok = True
                if not ok:
                    msg = f"{m.origin}: {fld} '{dep_s}' is not satisfiable by any package in this repository"
                    if strict and fld == "depends":
                        result.errors.append(msg)
                    else:
                        result.warnings.append(msg)


def _sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def fetch_source(
    src: dict[str, Any], cache_dir: Path, mirror_dirs: list[Path], timeout: float = 60.0
) -> tuple[Path | None, str | None]:
    """Obtain a url source into the content-addressed cache, verifying size and SHA-256."""
    sha = src["sha256"]
    size = src["size"]
    cached = cache_dir / "sha256" / sha[:2] / sha
    if cached.is_file():
        got = _sha256_file(cached)
        if got == (size, sha):
            return cached, None
        cached.unlink()
    candidates: list[Path] = []
    fname = src.get("filename")
    for md in mirror_dirs:
        if fname:
            candidates.append(md / fname)
        for u in src.get("urls", []):
            candidates.append(
                md / urllib.parse.unquote(urllib.parse.urlparse(u).path.rsplit("/", 1)[-1])
            )
    for c in candidates:
        if c.is_file() and _sha256_file(c) == (size, sha):
            cached.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(c, cached)
            return cached, None
    errors = []
    for u in src.get("urls", []):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - scheme checked by schema
                h = hashlib.sha256()
                part = cache_dir / "partial" / f"{sha}.part"
                part.parent.mkdir(parents=True, exist_ok=True)
                n = 0
                with part.open("wb") as f:
                    while chunk := resp.read(1 << 16):
                        n += len(chunk)
                        if n > size:
                            raise ValueError(f"more than the expected {size} bytes")
                        h.update(chunk)
                        f.write(chunk)
            if n != size or h.hexdigest() != sha:
                errors.append(f"{u}: size/sha256 mismatch (got {n} bytes, {h.hexdigest()})")
                part.unlink(missing_ok=True)
                continue
            cached.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part, cached)
            return cached, None
        except Exception as e:  # network errors of all kinds are reported, not raised
            errors.append(f"{u}: {e}")
    return None, "; ".join(errors) or "no URL or mirror file available"


def verify_sources(
    cfg: RepoConfig, manifests: list[Manifest], opts: BuildOptions, result: BuildResult
) -> dict[str, Path]:
    """Check repo artifacts (always) and url sources (with --verify-sources)."""
    artifacts: dict[str, Path] = {}
    cache = opts.cache_dir or (cfg.root / ".cache")
    for m in manifests:
        for s in m.data.get("sources") or []:
            kind = s.get("kind")
            if kind == "repo":
                path = cfg.artifacts_dir / s["path"].removeprefix("artifacts/")
                if not path.is_file():
                    result.errors.append(
                        f"{m.origin}: repo artifact {s['path']} not found under {cfg.artifacts_dir}"
                    )
                    continue
                if _sha256_file(path) != (s["size"], s["sha256"]):
                    result.errors.append(
                        f"{m.origin}: repo artifact {s['path']} size/sha256 mismatch"
                    )
                    continue
                artifacts[s["path"]] = path
            elif kind == "url" and opts.verify_sources:
                got, err = fetch_source(s, cache, opts.mirror_dirs)
                if err:
                    result.errors.append(f"{m.origin}: source {s['id']}: {err}")
    return artifacts


def _previous_snapshot(out: Path) -> tuple[int, Path] | None:
    snaps = out / "snapshots"
    if not snaps.is_dir():
        return None
    seqs = sorted(
        int(p.name) for p in snaps.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 8
    )
    if not seqs:
        return None
    return seqs[-1], snaps / f"{seqs[-1]:08d}"


def check_immutability(
    previous_root: Path, releases: list[AgixRelease], result: BuildResult
) -> int:
    """Compare with the newest snapshot under ``previous_root``. Returns its sequence (or 0)."""
    prev = _previous_snapshot(previous_root)
    if prev is None:
        return 0
    seq, snap = prev
    index_path = snap / "index.agix"
    if not index_path.is_file():
        result.errors.append(f"previous snapshot {snap} has no index.agix")
        return seq
    try:
        idx = read_agix(index_path.read_bytes())
    except Exception as e:
        result.errors.append(f"previous snapshot index is invalid: {e}")
        return seq
    old: dict[tuple[str, int, str, int], bytes] = {}
    for p in idx.packages():
        for vi in range(p.first_version, p.first_version + p.version_count):
            v = idx.version(vi)
            old[(p.id, v.epoch, v.upstream or "", v.revision)] = v.manifest_sha256
    for r in releases:
        key = r.manifest.identity()
        if key in old and old[key] != r.manifest_sha256:
            result.errors.append(
                f"{r.manifest.origin}: release {r.manifest.id} {r.manifest.version.text()} was already "
                f"published (snapshot {seq:08d}) with different content; bump the revision"
            )
    return seq


def check_case_collisions(paths: list[str], result: BuildResult) -> None:
    seen: dict[str, str] = {}
    for p in paths:
        if not p.isascii():
            result.errors.append(f"repository path {p!r} is not ASCII")
        low = p.lower()
        if low in seen and seen[low] != p:
            result.errors.append(f"paths differ only in case: {seen[low]!r} and {p!r}")
        seen.setdefault(low, p)


def build_repository(cfg: RepoConfig, opts: BuildOptions) -> BuildResult:
    result = BuildResult(out=opts.out)
    manifests = validate_definitions(cfg, opts.include_drafts, result)
    check_identities(manifests, result)
    check_dependencies(manifests, result, opts.strict_deps)
    if result.errors:
        return result
    artifacts = verify_sources(cfg, manifests, opts, result)
    if result.errors:
        return result

    out = opts.out
    prev = _previous_snapshot(opts.previous or out)
    prev_seq = prev[0] if prev else 0
    seq = opts.sequence if opts.sequence is not None else prev_seq + 1
    if seq <= prev_seq:
        result.errors.append(
            f"sequence {seq} must be greater than the previous snapshot {prev_seq}"
        )
        return result
    if not 1 <= seq <= 99999999:
        result.errors.append("sequence must be in 1..99999999 (8-digit snapshot directories)")
        return result
    snap_rel = f"snapshots/{seq:08d}"
    created = opts.created or _default_created()
    created_s = utc_timestamp(created)

    manifests.sort(key=lambda m: (m.id.encode(), m.epoch, m.upstream, m.revision))
    files: dict[str, bytes] = {}
    releases: list[AgixRelease] = []
    for m in manifests:
        data = canonical_bytes(m.data)
        rel = f"{snap_rel}/{m.snapshot_relpath()}"
        files[rel] = data
        releases.append(AgixRelease(m, rel, len(data), hashlib.sha256(data).digest()))
    check_case_collisions([*files, *artifacts, f"{snap_rel}/index.agix"], result)
    check_immutability(opts.previous or out, releases, result)
    if result.errors:
        return result

    meta = {
        "repository": cfg.repository,
        "sequence": str(seq),
        "generator": f"amiget-repo {__version__}",
        "created": created_s,
    }
    if cfg.title:
        meta["title"] = cfg.title
    try:
        index = write_agix(releases, meta)
    except Exception as e:
        result.errors.append(f"AGIX compilation failed: {e}")
        return result
    read_agix(index)  # self-check: the writer's output must pass strict validation
    files[f"{snap_rel}/index.agix"] = index
    index_sha = hashlib.sha256(index).hexdigest()
    release = Release(
        repository=cfg.repository,
        sequence=seq,
        index=f"{snap_rel}/index.agix",
        index_size=len(index),
        index_sha256=index_sha,
        created=created_s,
        valid_until=utc_timestamp(created + timedelta(days=opts.valid_days))
        if opts.valid_days
        else None,
    )
    release_bytes = release.to_bytes()
    result.sequence = seq
    result.snapshot = snap_rel
    result.index_sha256 = index_sha
    result.index_size = len(index)
    result.releases = len(releases)
    result.packages = len({m.id for m in manifests})
    if opts.dry_run:
        return result

    snap_dir = out / snap_rel
    if snap_dir.exists():
        result.errors.append(f"{snap_dir} already exists; snapshots are immutable")
        return result
    out.mkdir(parents=True, exist_ok=True)
    (out / "snapshots").mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".snap-", dir=out / "snapshots"))
    try:
        for rel, data in sorted(files.items()):
            target = tmp / rel[len(snap_rel) + 1 :]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        os.rename(tmp, snap_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    for rel, src in sorted(artifacts.items()):
        target = out / rel
        if target.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
    _atomic_write(out / "release", release_bytes)
    if opts.sign_with:
        _atomic_write(out / "release.sig", sign_release(release_bytes, opts.sign_with))
        write_public_keys(out, opts.sign_with)
        result.signed_by = [k.key_id for k in opts.sign_with]
    else:
        (out / "release.sig").unlink(missing_ok=True)
    return result


def write_public_keys(out: Path, keys: list[PrivateKey]) -> None:
    (out / "keys").mkdir(parents=True, exist_ok=True)
    for k in keys:
        _atomic_write(out / "keys" / f"{k.key_id}.pub", (k.public_text() + "\n").encode("ascii"))


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _default_created() -> datetime:
    sde = os.environ.get("SOURCE_DATE_EPOCH")
    if sde and sde.isdigit():
        return datetime.fromtimestamp(int(sde), UTC)
    return datetime.now(UTC).replace(microsecond=0)
