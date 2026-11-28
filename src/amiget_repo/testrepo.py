# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic synthetic test repository for end-to-end tests (all content CC0)."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .archive.hunk import build_hunk_file, build_slave
from .archive.lha import LhaEntry, write_lha

__all__ = ["TestRepo", "generate_testrepo"]

REPOSITORY = "org.amiget.test"
DATE = "28.11.2026"
MTIME = 1795867200  # 2026-11-28T12:00:00Z
LICENSE = {"name": "CC0 (synthetic test data)", "spdx": "CC0-1.0", "redistributable": True}
GENERATED = (
    "upstream",
    "packages",
    "user-archives",
    "artifacts",
    "amiget-repo.json",
    "TESTREPO.txt",
)


def exe(name: str, version: str, note: str = "") -> bytes:
    """A tiny valid AmigaDOS executable: moveq #0,d0; rts + $VER string."""
    code = bytes.fromhex("70004E75") + f"$VER: {name} {version} ({DATE})".encode() + b"\x00"
    if note:
        code += note.encode() + b"\x00"
    return build_hunk_file(code)


def library(name: str, version: str, note: str = "") -> bytes:
    """Synthetic library: moveq #-1,d0; rts (not loadable) + $VER string."""
    code = bytes.fromhex("70FF4E75") + f"$VER: {name} {version} ({DATE})".encode() + b"\x00"
    if note:
        code += note.encode() + b"\x00"
    return build_hunk_file(code)


def text(s: str) -> bytes:
    return s.replace("\n", "\n").encode("latin-1")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@dataclass
class Archive:
    filename: str
    data: bytes


@dataclass
class TestRepo:
    root: Path
    base_url: str
    manifests: dict[str, dict[str, Any]]
    archives: dict[str, bytes]
    user_archives: dict[str, bytes]


def _lha(
    files: list[tuple[str, bytes | None]],
    method: str = "-lh5-",
    level: int = 1,
    protection: dict[str, int] | None = None,
    comments: dict[str, str] | None = None,
) -> bytes:
    entries = []
    for path, data in files:
        m = "-lhd-" if data is None else method
        if level == 0 and data is None:
            continue
        entries.append(
            LhaEntry(
                path,
                data,
                m,
                level,
                MTIME,
                attributes=(protection or {}).get(path, 0),
                comment=(comments or {}).get(path),
            )
        )
    return write_lha(entries)


def generate_testrepo(out: Path, base_url: str, force: bool = False) -> TestRepo:
    base_url = base_url.rstrip("/")
    if out.exists() and any(out.iterdir()):
        if not force:
            raise FileExistsError(f"{out} is not empty (use --force to regenerate)")
        for name in GENERATED:
            p = out / name
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
    out.mkdir(parents=True, exist_ok=True)

    archives: dict[str, bytes] = {}
    manifests: dict[str, dict[str, Any]] = {}

    def url_source(filename: str, sid: str = "main", **extra: Any) -> dict[str, Any]:
        data = archives[filename]
        s = {
            "id": sid,
            "kind": "url",
            "urls": [f"{base_url}/upstream/{filename}"],
            "filename": filename,
            "size": len(data),
            "sha256": sha(data),
            "archive": "lha",
        }
        s.update(extra)
        return s

    def manifest(path: str, **fields: Any) -> dict[str, Any]:
        m: dict[str, Any] = {
            "format": 1,
            "revision": 1,
            "license": LICENSE,
            "quality": "tested",
            "authors": ["amiget project (synthetic)"],
            "provenance": {"importer": "testrepo", "note": "synthetic CC0 test data"},
        }
        m.update(fields)
        manifests[path] = m
        return m

    # --- hellolib 1.0 / 1.1 ------------------------------------------------------------
    for ver, level in (("1.0", 1), ("1.1", 2)):
        files: list[tuple[str, bytes | None]] = [
            ("HelloLib", None),
            ("HelloLib/Libs", None),
            ("HelloLib/Libs/hello.library", library("hello.library", ver)),
            ("HelloLib/Docs", None),
            (
                "HelloLib/Docs/HelloLib.readme",
                text(f"hello.library {ver}\nA synthetic test library.\n"),
            ),
            ("HelloLib/Docs/License.txt", text("CC0 1.0 Universal - synthetic test data\n")),
        ]
        if ver == "1.0":
            files.append(("HelloLib/Docs/History.txt", text("1.0 initial release\n")))
        else:
            files.append(("HelloLib/Libs/hello-extra.library", library("hello-extra.library", ver)))
        fn = f"hellolib-{ver}.lha"
        archives[fn] = _lha(files, "-lh5-", level)
        install: list[dict[str, Any]] = [
            {"op": "copy", "source": "main", "from": "HelloLib/Libs/hello.library", "to": "LIBS:"},
        ]
        if ver == "1.1":
            install.append(
                {
                    "op": "copy",
                    "source": "main",
                    "from": "HelloLib/Libs/hello-extra.library",
                    "to": "LIBS:",
                }
            )
        install.append(
            {
                "op": "copy_tree",
                "source": "main",
                "from": "HelloLib/Docs",
                "to": "${DOCDIR}/HelloLib",
            }
        )
        manifest(
            f"libraries/hellolib/hellolib-{ver}.json",
            id="hellolib",
            name="Hello Library",
            version=ver,
            summary="Synthetic shared library used by the end-to-end tests",
            categories=["libraries/misc"],
            requires={"os": ">= 37"},
            sources=[url_source(fn)],
            install=install,
        )

    # --- hello-tool 1.2 / 1.3 ----------------------------------------------------------------
    for ver, method, level, libver, prefs in (
        ("1.2", "-lh5-", 0, "1.0", "GREETING=Hello\n"),
        ("1.3", "-lh0-", 1, "1.1", "GREETING=Hello, Amiga\nCOLOR=1\n"),
    ):
        fn = f"hello-tool-{ver}.lha"
        archives[fn] = _lha(
            [
                ("HelloTool", None),
                ("HelloTool/C/Hello", exe("Hello", ver)),
                (
                    "HelloTool/Docs/HelloTool.guide",
                    text(
                        f'@database HelloTool.guide\n@node main "Hello {ver}"\nSynthetic.\n@endnode\n'
                    ),
                ),
                ("HelloTool/Docs/ReadMe", text(f"Hello Tool {ver} - synthetic\n")),
                ("HelloTool/hello.prefs", text(prefs)),
            ],
            method,
            level,
            protection={"HelloTool/C/Hello": 0x00},
            comments={"HelloTool/C/Hello": "synthetic test command"} if level else None,
        )
        manifest(
            f"commands/hello-tool/hello-tool-{ver}.json",
            id="hello-tool",
            name="Hello Tool",
            version=ver,
            summary="Prints a friendly greeting (synthetic)",
            categories=["utilities/cli"],
            depends=[f"hellolib >= {libver}"],
            requires={"os": ">= 37"},
            options={
                "docs": {"type": "bool", "default": True, "description": "Install documentation"}
            },
            sources=[url_source(fn)],
            install=[
                {"op": "copy", "source": "main", "from": "HelloTool/C/Hello", "to": "C:"},
                {"op": "set_protection", "path": "C:Hello", "protection": "rwed"},
                {
                    "op": "copy_tree",
                    "source": "main",
                    "from": "HelloTool/Docs",
                    "to": "${DOCDIR}/HelloTool",
                    "when": {"option": "docs", "equals": True},
                },
                {
                    "op": "install_config",
                    "source": "main",
                    "from": "HelloTool/hello.prefs",
                    "to": "ENVARC:hello.prefs",
                    "policy": "replace-unmodified",
                },
            ],
        )

    # --- shared-a / shared-b ------------------------------------------------------------------
    shared_lib = library("shared.library", "2.0", "byte-identical in shared-a and shared-b")
    for pid, d, method in (("shared-a", "SharedA", "-lh5-"), ("shared-b", "SharedB", "-lh0-")):
        fn = f"{pid}-1.0.lha"
        archives[fn] = _lha(
            [(f"{d}/Libs/shared.library", shared_lib), (f"{d}/C/{d}", exe(d, "1.0"))], method, 2
        )
        manifest(
            f"libraries/{pid}/{pid}-1.0.json",
            id=pid,
            name=f"Shared {d[-1]}",
            version="1.0",
            summary=f"Installs the shared library plus its own tool {d}",
            categories=["libraries/misc"],
            sources=[url_source(fn)],
            install=[
                {"op": "copy", "source": "main", "from": f"{d}/Libs/shared.library", "to": "LIBS:"},
                {"op": "copy", "source": "main", "from": f"{d}/C/{d}", "to": "C:"},
            ],
        )

    # --- clash-tool / declared-conflict --------------------------------------------------------
    archives["clash-tool-1.0.lha"] = _lha(
        [("ClashTool/C/Hello", exe("Hello", "9.9", "clash-tool variant"))]
    )
    manifest(
        "commands/clash-tool/clash-tool-1.0.json",
        id="clash-tool",
        name="Clash Tool",
        version="1.0",
        summary="Installs a different C:Hello without declaring a conflict",
        categories=["utilities/cli"],
        sources=[url_source("clash-tool-1.0.lha")],
        install=[{"op": "copy", "source": "main", "from": "ClashTool/C/Hello", "to": "C:"}],
    )
    archives["declared-conflict-1.0.lha"] = _lha(
        [("DeclaredConflict/C/DeclaredConflict", exe("DeclaredConflict", "1.0"))], "-lh5-", 0
    )
    manifest(
        "commands/declared-conflict/declared-conflict-1.0.json",
        id="declared-conflict",
        name="Declared Conflict",
        version="1.0",
        summary="Declares a conflict with hello-tool",
        categories=["utilities/cli"],
        conflicts=["hello-tool"],
        sources=[url_source("declared-conflict-1.0.lha")],
        install=[
            {
                "op": "copy",
                "source": "main",
                "from": "DeclaredConflict/C/DeclaredConflict",
                "to": "C:",
            }
        ],
    )

    # --- TCP stacks, netapp, external --------------------------------------------------------------
    for pid, d, ver in (("tcp-a", "TcpA", "4.1"), ("tcp-b", "TcpB", "4.2")):
        fn = f"{pid}-1.0.lha"
        archives[fn] = _lha(
            [(f"{d}/Libs/bsdsocket.library", library("bsdsocket.library", ver, pid))]
        )
        manifest(
            f"network/{pid}/{pid}-1.0.json",
            id=pid,
            name=f"TCP stack {d[-1]}",
            version="1.0",
            summary=f"Synthetic TCP/IP stack {d[-1]} providing api:bsdsocket",
            categories=["network/tcp"],
            provides=["api:bsdsocket = 4"],
            sources=[url_source(fn)],
            install=[
                {
                    "op": "copy",
                    "source": "main",
                    "from": f"{d}/Libs/bsdsocket.library",
                    "to": "LIBS:",
                }
            ],
        )
    archives["netapp-1.0.lha"] = _lha([("NetApp/C/NetApp", exe("NetApp", "1.0"))])
    manifest(
        "network/netapp/netapp-1.0.json",
        id="netapp",
        name="Net App",
        version="1.0",
        summary="Needs any bsdsocket.library provider",
        categories=["network/misc"],
        depends=["tcp-a | tcp-b | api:bsdsocket"],
        sources=[url_source("netapp-1.0.lha")],
        install=[{"op": "copy", "source": "main", "from": "NetApp/C/NetApp", "to": "C:"}],
    )
    manifest(
        "network/net-external/net-external-1.0.json",
        id="net-external",
        kind="external",
        name="Externally installed TCP/IP stack",
        version="1.0",
        summary="Detects a bsdsocket.library installed outside amiget",
        categories=["network/tcp"],
        provides=["api:bsdsocket"],
        probes=[{"file": "LIBS:bsdsocket.library"}],
    )

    # --- meta, cycles -------------------------------------------------------------------------
    manifest(
        "meta/meta-hello/meta-hello-1.0.json",
        id="meta-hello",
        kind="meta",
        name="Hello bundle",
        version="1.0",
        summary="Metapackage pulling in hello-tool and shared-a",
        categories=["meta"],
        depends=["hello-tool", "shared-a"],
    )
    for pid, other, d in (("cycle-a", "cycle-b", "CycleA"), ("cycle-b", "cycle-a", "CycleB")):
        fn = f"{pid}-1.0.lha"
        archives[fn] = _lha([(f"{d}/C/{d}", exe(d, "1.0"))], "-lh5-", 2)
        manifest(
            f"commands/{pid}/{pid}-1.0.json",
            id=pid,
            name=f"Cycle {d[-1]}",
            version="1.0",
            summary=f"Depends on {other} (dependency cycle test)",
            categories=["utilities/misc"],
            depends=[other],
            sources=[url_source(fn)],
            install=[{"op": "copy", "source": "main", "from": f"{d}/C/{d}", "to": "C:"}],
        )

    # --- variant-tool ---------------------------------------------------------------------------
    for v in ("020", "000"):
        archives[f"variant-tool-1.0-{v}.lha"] = _lha(
            [("VariantTool/C/VTool", exe("VTool", "1.0", f"{v} build"))], "-lh5-", 1
        )
    manifest(
        "commands/variant-tool/variant-tool-1.0.json",
        id="variant-tool",
        name="Variant Tool",
        version="1.0",
        summary="Different C:VTool per CPU variant",
        categories=["utilities/cli"],
        variants=[
            {"id": "020", "description": "68020+ build", "when": {"cpu_feature": "isa020"}},
            {"id": "000", "description": "Generic 68000 build"},
        ],
        sources=[
            url_source("variant-tool-1.0-020.lha", "main020", when={"variant": "020"}),
            url_source("variant-tool-1.0-000.lha", "main000", when={"variant": "000"}),
        ],
        install=[
            {
                "op": "copy",
                "source": "main020",
                "from": "VariantTool/C/VTool",
                "to": "C:",
                "when": {"variant": "020"},
            },
            {
                "op": "copy",
                "source": "main000",
                "from": "VariantTool/C/VTool",
                "to": "C:",
                "when": {"variant": "000"},
            },
        ],
    )

    # --- synthetic WHDLoad stand-in ---------------------------------------------------------------
    archives["whdload-18.9.lha"] = _lha(
        [
            ("WHDLoad", None),
            (
                "WHDLoad/C/WHDLoad",
                exe("WHDLoad", "18.9", "SYNTHETIC stand-in, not the real WHDLoad"),
            ),
            ("WHDLoad/ReadMe", text("Synthetic WHDLoad stand-in for amiget tests. Not WHDLoad.\n")),
        ],
        "-lh5-",
        2,
    )
    manifest(
        "games/whdload-18.9.json",
        id="whdload",
        name="WHDLoad (synthetic test stand-in)",
        version="18.9",
        summary="SYNTHETIC stand-in for WHDLoad, test repository only",
        categories=["games/support"],
        sources=[url_source("whdload-18.9.lha")],
        install=[{"op": "copy", "source": "main", "from": "WHDLoad/C/WHDLoad", "to": "C:"}],
    )

    # --- game:testgame 1.0 / 1.1 + user archives ---------------------------------------------------
    disk1 = bytes((i * 7 + 3) & 0xFF for i in range(8192))
    icon = bytes.fromhex("E3100001") + b"synthetic icon bytes, not a real DiskObject" + b"\x00" * 16
    highscores = b"AMIGETHS" + bytes(56)
    user_archives: dict[str, bytes] = {}
    slaves: dict[str, bytes] = {}
    for ver in ("1.0", "1.1"):
        slave = build_slave(
            17,
            "Test Game",
            "2026 amiget project (synthetic)",
            f"synthetic test slave {ver}",
            "data",
        )
        slaves[ver] = slave
        fn = f"TestGame_v{ver}_0001.lha"
        user_archives[fn] = _lha(
            [
                ("TestGame", None),
                ("TestGame/TestGame.slave", slave),
                ("TestGame/TestGame.info", icon),
                ("TestGame/data", None),
                ("TestGame/data/disk.1", disk1),
                ("TestGame/highscores", highscores),
            ],
            "-lh5-",
            1,
        )
    for ver in ("1.0", "1.1"):
        fn = f"TestGame_v{ver}_0001.lha"
        game = {
            "title": "Test Game",
            "alt_titles": ["Testspiel"],
            "year": 2026,
            "developer": "amiget project",
            "genres": ["platform", "action"],
            "languages": ["en"],
            "chipset": ["ocs", "ecs"],
            "controls": ["joystick"],
            "whdload": {
                "install_name": "TestGame",
                "min_version": 17,
                "slaves": [
                    {
                        "path": "TestGame/TestGame.slave",
                        "version": ver,
                        "sha256": sha(slaves[ver]),
                        "requires_version": 17,
                        "datasets": ["v1"],
                    }
                ],
            },
            "ids": {"whdload": "TestGame", "title": "testgame"},
            "data": "user",
            "editions": [
                {
                    "id": "ocs-en",
                    "description": "Synthetic original release",
                    "chipset": ["ocs"],
                    "languages": ["en"],
                    "datasets": [
                        {
                            "id": "v1",
                            "description": "Synthetic disk set",
                            "fingerprints": [
                                {
                                    "path": "TestGame/data/disk.1",
                                    "size": len(disk1),
                                    "sha256": sha(disk1),
                                }
                            ],
                        }
                    ],
                }
            ],
            "provenance": {
                "importer": "testrepo",
                "note": "synthetic; publisher, players and hardware deliberately unknown",
            },
        }
        manifest(
            f"games/testgame-{ver}.json",
            id="game:testgame",
            kind="game",
            name="Test Game",
            version=ver,
            summary="Synthetic WHDLoad game for end-to-end tests",
            categories=["games/platform"],
            license={
                "name": "Synthetic test data (CC0)",
                "spdx": "CC0-1.0",
                "redistributable": False,
            },
            depends=["whdload >= 17"],
            sources=[
                {
                    "id": "game",
                    "kind": "user",
                    "archive": "lha",
                    "match": {
                        "filename": [f"TestGame_v{ver}*.lha", "TestGame*.lha"],
                        "contains": ["TestGame/TestGame.slave"],
                        "slave": {"path": "TestGame/TestGame.slave", "sha256": [sha(slaves[ver])]},
                        "sha256": [sha(user_archives[fn])],
                    },
                }
            ],
            install=[
                {
                    "op": "copy_tree",
                    "source": "game",
                    "from": "TestGame",
                    "to": "${GAMESDIR}/TestGame",
                }
            ],
            game=game,
        )

    # --- artifact-tool (repo-hosted artifact) -----------------------------------------------------
    art = _lha(
        [("ArtifactTool/C/ArtifactTool", exe("ArtifactTool", "1.0", "repository-hosted"))],
        "-lh5-",
        1,
    )
    art_sha = sha(art)
    art_rel = f"artifacts/{art_sha[:2]}/{art_sha}"
    manifest(
        "commands/artifact-tool/artifact-tool-1.0.json",
        id="artifact-tool",
        name="Artifact Tool",
        version="1.0",
        summary="Fetched from the repository's own artifacts/ directory",
        categories=["utilities/cli"],
        sources=[
            {
                "id": "main",
                "kind": "repo",
                "path": art_rel,
                "filename": "artifact-tool-1.0.lha",
                "size": len(art),
                "sha256": art_sha,
                "archive": "lha",
            }
        ],
        install=[
            {"op": "copy", "source": "main", "from": "ArtifactTool/C/ArtifactTool", "to": "C:"}
        ],
    )

    # --- write everything -------------------------------------------------------------------------
    (out / "amiget-repo.json").write_text(
        json.dumps(
            {
                "format": 1,
                "repository": REPOSITORY,
                "title": "amiget end-to-end test repository",
                "packages": "packages",
                "artifacts": "artifacts",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    for fn, data in archives.items():
        _write(out / "upstream" / fn, data)
    for fn, data in user_archives.items():
        _write(out / "user-archives" / fn, data)
    _write(out / art_rel, art)
    for rel, m in manifests.items():
        _write(
            out / "packages" / rel,
            (json.dumps(m, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        )
    lines = [
        "amiget synthetic test repository (generated by `amiget-repo testrepo`; all content CC0).",
        f"base URL used for url sources: {base_url}/upstream/<file>",
        "",
        "upstream archives:",
        *[f"  {sha(d)}  {len(d):7d}  upstream/{fn}" for fn, d in sorted(archives.items())],
        "user-supplied archives:",
        *[
            f"  {sha(d)}  {len(d):7d}  user-archives/{fn}"
            for fn, d in sorted(user_archives.items())
        ],
        "repository artifacts:",
        f"  {art_sha}  {len(art):7d}  {art_rel}",
        "slaves:",
        *[f"  {sha(s)}  TestGame.slave (release {v})" for v, s in slaves.items()],
        "",
    ]
    (out / "TESTREPO.txt").write_text("\n".join(lines), encoding="utf-8")
    return TestRepo(out, base_url, manifests, archives, user_archives)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
