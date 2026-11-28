# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive inspection for packagers and (future) LLM recipe generation.

Everything read from an archive is untrusted. Nothing is extracted to disk by
``inspect_archive``; members are decompressed in memory within size limits.
``safe_extract`` writes only below a caller-provided (temporary) directory.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hunk import HunkError, find_ver_strings, is_hunk_file, parse_slave
from .lha import (
    DEFAULT_MAX_ENTRIES,
    LhaError,
    UnsupportedMethod,
    extract_member,
    iter_headers,
)

__all__ = [
    "ArchiveError",
    "Limits",
    "classify_path",
    "detect_type",
    "inspect_archive",
    "list_members",
    "safe_extract",
]

INSPECTION_FORMAT = "amiget-archive-inspection/1"
README_RE = re.compile(r"(^|/)(read[ _-]?me[^/]*|[^/]+\.readme|[^/]+\.(txt|doc|guide|1st))$", re.I)
INSTALLER_KEYWORDS = (
    b"(welcome",
    b"(copyfiles",
    b"(copylib",
    b"(set @default-dest",
    b"(askdir",
    b"(exit",
    b"(message",
    b"(makedir",
    b"(working",
)


class ArchiveError(ValueError):
    pass


@dataclass
class Limits:
    max_archive: int = 256 * 1024 * 1024
    max_entry: int = 64 * 1024 * 1024
    max_total: int = 512 * 1024 * 1024
    max_entries: int = DEFAULT_MAX_ENTRIES
    readme_excerpt: int = 4096


def classify_path(path: str) -> list[str]:
    """Return safety flags for an archive member path (empty list = safe)."""
    flags: list[str] = []
    if path == "":
        return ["empty"]
    if path.startswith("/") or path.startswith("\\"):
        flags.append("absolute-or-parent")
    if ":" in path:
        flags.append("volume")
    segs = path.split("/")
    if ".." in segs:
        flags.append("parent-reference")
    if "." in segs:
        flags.append("dot-segment")
    if "" in segs[1:-1] or path.endswith("//"):
        flags.append("amigados-parent")  # "a//b" means parent directory on AmigaDOS
    if any(ord(c) < 32 for c in path):
        flags.append("control-characters")
    return flags


def detect_type(data: bytes) -> str:
    if data[:4] == b"PK\x03\x04" or data[:4] == b"PK\x05\x06":
        return "zip"
    if len(data) >= 21 and data[2:4] == b"-l" and data[6:7] == b"-":
        return "lha"
    if b"-lh" in data[:65536] or b"-lz" in data[:65536]:
        return "lha"  # possibly self-extracting
    return "file"


@dataclass
class _Member:
    path: str
    size: int
    packed_size: int
    method: str
    crc: str | None
    is_dir: bool
    attributes: dict[str, Any]
    comment: str | None
    mtime: int | None
    content: bytes | None
    error: str | None


def list_members(data: bytes, kind: str, limits: Limits) -> list[_Member]:
    out: list[_Member] = []
    if kind == "lha":
        total = 0
        try:
            for m in iter_headers(data, max_entries=limits.max_entries):
                content: bytes | None = None
                err: str | None = None
                if not m.is_dir:
                    total += m.size
                    if total > limits.max_total:
                        raise ArchiveError(f"archive expands beyond {limits.max_total} bytes")
                    try:
                        content = extract_member(data, m, limits.max_entry)
                    except UnsupportedMethod as e:
                        err = f"unsupported-method: {e}"
                    except LhaError as e:
                        err = str(e)
                attrs: dict[str, Any] = {"os": m.os_id, "level": m.level, "raw": m.attributes}
                if m.amiga_protection:
                    attrs["amiga_protection"] = m.amiga_protection
                if m.unix_mode is not None:
                    attrs["unix_mode"] = oct(m.unix_mode)
                out.append(
                    _Member(
                        m.path,
                        m.size,
                        m.packed_size,
                        m.method,
                        f"{m.crc:04x}",
                        m.is_dir,
                        attrs,
                        m.comment,
                        m.mtime,
                        content,
                        err,
                    )
                )
        except LhaError as e:
            raise ArchiveError(f"malformed LHA archive: {e}") from None
        return out
    if kind == "zip":
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise ArchiveError(f"malformed ZIP archive: {e}") from None
        infos = zf.infolist()
        if len(infos) > limits.max_entries:
            raise ArchiveError("too many archive entries")
        total = 0
        for zi in infos:
            content = None
            err = None
            is_dir = zi.is_dir()
            if not is_dir:
                total += zi.file_size
                if total > limits.max_total:
                    raise ArchiveError(f"archive expands beyond {limits.max_total} bytes")
                if zi.file_size > limits.max_entry:
                    err = f"entry larger than limit {limits.max_entry}"
                elif zi.flag_bits & 1:
                    err = "encrypted entry"
                else:
                    try:
                        with zf.open(zi) as f:
                            content = f.read(limits.max_entry + 1)
                        if len(content) > limits.max_entry:
                            content, err = None, "entry larger than limit"
                    except (zipfile.BadZipFile, NotImplementedError, OSError, EOFError) as e:
                        err = str(e)
            out.append(
                _Member(
                    zi.filename.rstrip("/"),
                    zi.file_size,
                    zi.compress_size,
                    {0: "stored", 8: "deflate", 12: "bzip2", 14: "lzma"}.get(
                        zi.compress_type, str(zi.compress_type)
                    ),
                    f"{zi.CRC:08x}",
                    is_dir,
                    {"external": zi.external_attr, "create_system": zi.create_system},
                    zi.comment.decode("latin-1") or None,
                    None,
                    content,
                    err,
                )
            )
        return out
    raise ArchiveError(f"not a supported archive ({kind})")


def _text(b: bytes, n: int) -> str:
    return b[:n].decode("latin-1").replace("\r\n", "\n")


def _tree(paths: list[tuple[str, bool]]) -> dict[str, Any]:
    root: dict[str, Any] = {}
    for p, is_dir in paths:
        node = root
        segs = [s for s in p.split("/") if s]
        for i, seg in enumerate(segs):
            last = i == len(segs) - 1
            if last and not is_dir:
                node.setdefault(seg, None)
            else:
                child = node.get(seg)
                if not isinstance(child, dict):
                    child = {}
                    node[seg] = child
                node = child
    return root


def inspect_archive(
    data: bytes, filename: str = "", limits: Limits | None = None
) -> dict[str, Any]:
    limits = limits or Limits()
    if len(data) > limits.max_archive:
        raise ArchiveError(f"archive larger than {limits.max_archive} bytes")
    kind = detect_type(data)
    result: dict[str, Any] = {
        "format": INSPECTION_FORMAT,
        "filename": filename,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "type": kind,
    }
    if kind == "file":
        result["entries"] = []
        result["single_file"] = _classify_content(filename, data)
        return result
    members = list_members(data, kind, limits)
    entries = []
    warnings: list[str] = []
    unsafe: list[dict[str, Any]] = []
    readmes, installers, exes, libs, slaves, vers, icons = [], [], [], [], [], [], []
    seen_lower: dict[str, str] = {}
    for m in members:
        flags = classify_path(m.path)
        if flags:
            unsafe.append({"path": m.path, "flags": flags})
        low = m.path.lower()
        if low in seen_lower and seen_lower[low] != m.path:
            warnings.append(f"case-insensitive path collision: {seen_lower[low]!r} vs {m.path!r}")
        seen_lower.setdefault(low, m.path)
        e: dict[str, Any] = {
            "path": m.path,
            "type": "dir" if m.is_dir else "file",
            "size": m.size,
            "packed_size": m.packed_size,
            "method": m.method,
            "crc": m.crc,
            "attributes": m.attributes,
        }
        if m.comment:
            e["comment"] = m.comment
        if m.mtime is not None:
            e["mtime"] = m.mtime
        if m.error:
            e["error"] = m.error
            warnings.append(f"{m.path}: {m.error}")
        if m.content is not None and not m.is_dir:
            e["sha256"] = hashlib.sha256(m.content).hexdigest()
            info = _classify_content(m.path, m.content)
            e.update({k: v for k, v in info.items() if k in ("hunk", "ver")})
            base = m.path.rsplit("/", 1)[-1]
            if README_RE.search(m.path) and not info.get("hunk"):
                readmes.append(
                    {
                        "path": m.path,
                        "size": m.size,
                        "excerpt": _text(m.content, limits.readme_excerpt),
                    }
                )
            if (
                base.lower().startswith("install")
                and not base.lower().endswith(".info")
                and not info.get("hunk")
            ):
                lowc = m.content[:65536].lower()
                is_script = any(k in lowc for k in INSTALLER_KEYWORDS)
                installers.append(
                    {
                        "path": m.path,
                        "size": m.size,
                        "installer_script": is_script,
                        "excerpt": _text(m.content, limits.readme_excerpt),
                    }
                )
            if base.lower().endswith(".info"):
                icons.append(m.path)
            if info.get("hunk"):
                if base.lower().endswith(".library"):
                    libs.append({"path": m.path, "ver": info.get("ver", [])})
                elif "slave" in info:
                    pass
                else:
                    exes.append({"path": m.path, "ver": info.get("ver", [])})
            elif base.lower().endswith(".library"):
                libs.append({"path": m.path, "ver": info.get("ver", []), "note": "no hunk header"})
            if "slave" in info or base.lower().endswith(".slave"):
                slaves.append(
                    {
                        "path": m.path,
                        "sha256": e["sha256"],
                        **(
                            {"slave": info["slave"]}
                            if "slave" in info
                            else {"error": info.get("slave_error")}
                        ),
                    }
                )
            for v in info.get("ver", []):
                vers.append({"path": m.path, "ver": v})
        entries.append(e)
    top = sorted({m.path.split("/")[0] for m in members if m.path})
    result.update(
        {
            "entry_count": len(entries),
            "total_size": sum(m.size for m in members),
            "entries": entries,
            "top_level": top,
            "tree": _tree([(m.path, m.is_dir) for m in members]),
            "readmes": readmes,
            "installer_scripts": installers,
            "executables": exes,
            "libraries": libs,
            "whdload_slaves": slaves,
            "icons": icons,
            "ver_strings": vers,
            "unsafe_paths": unsafe,
            "warnings": warnings,
        }
    )
    return result


def _classify_content(path: str, content: bytes) -> dict[str, Any]:
    info: dict[str, Any] = {}
    vs = find_ver_strings(content[: 256 * 1024])
    if vs:
        info["ver"] = vs
    if is_hunk_file(content):
        info["hunk"] = True
        if b"WHDLOADS" in content[:4096]:
            try:
                info["slave"] = parse_slave(content).to_json()
            except HunkError as e:
                info["slave_error"] = str(e)
        elif path.lower().endswith(".slave"):
            info["slave_error"] = "no WHDLoadSlave structure"
    return info


def safe_extract(data: bytes, dest: Path, limits: Limits | None = None) -> list[str]:
    """Extract into ``dest`` (which must exist and be empty), skipping unsafe paths.

    Returns the list of extracted relative paths. Never follows or creates links.
    """
    limits = limits or Limits()
    dest = dest.resolve()
    if not dest.is_dir() or any(dest.iterdir()):
        raise ArchiveError("destination must be an existing empty directory")
    members = list_members(data, detect_type(data), limits)
    done = []
    for m in members:
        if classify_path(m.path) or m.error:
            continue
        target = (dest / m.path).resolve()
        if dest not in target.parents and target != dest:
            continue
        if m.is_dir:
            target.mkdir(parents=True, exist_ok=True)
            continue
        if m.content is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644
        )
        with os.fdopen(fd, "wb") as f:
            f.write(m.content)
        done.append(m.path)
    return done
