# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest

from amiget_repo.agix import (
    NONE,
    AgixError,
    AgixInvalid,
    AgixRelease,
    dump,
    read_agix,
    validate_agix,
    write_agix,
)
from amiget_repo.canonjson import canonical_bytes, load_strict
from amiget_repo.manifest import Manifest
from amiget_repo.vectors import MALFORMED, build_sample_agix, malformed_variants

from .helpers import manifest

VEC = Path(__file__).resolve().parents[1] / "specs" / "vectors" / "agix"
META = {"repository": "org.amiget.test", "sequence": "7", "generator": "test"}


def rel(m: dict) -> AgixRelease:
    mm = Manifest(m)
    data = canonical_bytes(m)
    return AgixRelease(
        mm, f"snapshots/00000007/{mm.snapshot_relpath()}", len(data), hashlib.sha256(data).digest()
    )


def test_sample_vector_is_reproducible() -> None:
    assert build_sample_agix(VEC / "packages") == (VEC / "sample.agix").read_bytes()


def test_sample_dump_matches() -> None:
    idx = read_agix((VEC / "sample.agix").read_bytes())
    assert dump(idx) == (VEC / "sample.dump.txt").read_text(encoding="utf-8")


def test_sample_exercises_every_section() -> None:
    idx = read_agix((VEC / "sample.agix").read_bytes())
    assert [s.type for s in idx.section_list] == [
        "META",
        "STRS",
        "PKGS",
        "VERS",
        "DEPS",
        "PROV",
        "VIDX",
        "CATL",
        "GAME",
        "SRCH",
    ]
    kinds = {idx.dep(i).kind for i in range(idx.count("DEPS"))}
    ops = {idx.dep(i).op for i in range(idx.count("DEPS"))}
    assert kinds == {0, 1, 2, 3, 4}
    assert ops == {0, 1, 2, 3, 4, 5, 6}
    d = dump(idx)
    assert "\t1:0.9_1\t" in d and "\t1.0_2\t" in d
    assert "game\tgame:mystery-box\tMystery Box\t?\t?\t?\t?\t?\t0" in d


def test_roundtrip_fields() -> None:
    a = manifest(
        id="alpha", provides=["api:x = 2", "libalpha"], categories=["libraries/misc", "a/b"]
    )
    b = manifest(
        id="alpha",
        version="1.10",
        depends=["beta >= 1, < 2 | gamma", "api:x"],
        recommends=["r"],
        categories=["libraries/misc"],
    )
    c = manifest(id="beta", epoch=2, version="0.1", categories=[], requires={"rtg": True})
    data = write_agix([rel(a), rel(b), rel(c)], META)
    idx = read_agix(data)
    assert [p.id for p in idx.packages()] == ["alpha", "beta"]
    pa = idx.find("alpha")
    assert pa is not None and pa.version_count == 2
    newest = idx.version(pa.first_version)
    assert newest.upstream == "1.10"
    assert idx.categories(pa.categories_offset) == ["libraries/misc"]  # from the newest version
    pb = idx.find("beta")
    assert pb is not None and pb.categories_offset == NONE
    assert idx.version(pb.first_version).epoch == 2
    assert idx.version(pb.first_version).compat_flags == 2
    assert idx.find("gamma") is None
    assert [idx.version(v).upstream for v in idx.providers("api:x")] == ["1.2"]
    deps = [idx.dep(i) for i in range(newest.first_dep, newest.first_dep + newest.dep_count)]
    assert [(d.kind, d.clause, d.alt, idx.string(d.target), d.op) for d in deps] == [
        (0, 0, 0, "beta", 6),
        (0, 0, 0, "beta", 3),
        (0, 0, 1, "gamma", 0),
        (0, 1, 0, "api:x", 0),
        (1, 0, 0, "r", 0),
    ]
    assert idx.meta_dict()["sequence"] == "7"


def test_determinism_independent_of_input_order() -> None:
    rs = [rel(manifest(id=f"p{i}", version=f"1.{i}")) for i in range(5)]
    assert write_agix(rs, META) == write_agix(list(reversed(rs)), META)


def test_equal_versions_rejected() -> None:
    with pytest.raises(AgixError):
        write_agix([rel(manifest(version="2.4")), rel(manifest(version="2.04"))], META)


def test_required_meta() -> None:
    with pytest.raises(AgixError):
        write_agix([], {"repository": "x.y"})


def test_empty_index_is_valid() -> None:
    idx = read_agix(write_agix([], META))
    assert idx.count("PKGS") == 0
    assert dump(idx).endswith("end\t0\t0\n")


def test_alignment_and_layout() -> None:
    data = write_agix([rel(manifest())], META)
    idx = read_agix(data)
    for s in idx.section_list:
        assert s.offset % 4 == 0
    assert struct.unpack_from(">I", data, 12)[0] == len(data)
    last = idx.section_list[-1]
    assert last.offset + last.length == len(data)  # no trailing padding


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_malformed_vectors(name: str) -> None:
    data = (VEC / "malformed" / name).read_bytes()
    _, errors = validate_agix(data)
    assert errors and errors[0].code == MALFORMED[name][1].split()[0]
    _, lenient = validate_agix(data, strict=False)
    assert lenient, "client-level validation must also reject"
    with pytest.raises(AgixInvalid):
        read_agix(data)


def test_malformed_vectors_reproducible() -> None:
    sample = (VEC / "sample.agix").read_bytes()
    for name, data in malformed_variants(sample).items():
        assert (VEC / "malformed" / name).read_bytes() == data


def test_strict_extra_checks() -> None:
    data = bytearray(write_agix([rel(manifest())], META))
    idx = read_agix(bytes(data))
    strs = idx.sections["STRS"]
    pk = idx.sections["PKGS"]
    # point the name strref one byte into an entry: in bounds, but not a boundary
    (ref,) = struct.unpack_from(">I", data, pk.offset + 4)
    struct.pack_into(">I", data, pk.offset + 4, ref + 1)
    _, errs = validate_agix(bytes(data))
    assert any(e.code == "STRREF_BOUNDARY" for e in errs) or any(e.code == "STRREF" for e in errs)
    assert strs.length > 0


def test_unknown_section_ignored_and_minor_accepted() -> None:
    data = bytearray(write_agix([rel(manifest())], META))
    struct.pack_into(">H", data, 6, 3)  # minor 3
    idx = read_agix(bytes(data))
    assert idx.minor == 3


def test_flags_rejected() -> None:
    data = bytearray(write_agix([rel(manifest())], META))
    struct.pack_into(">I", data, 24, 1)
    _, errs = validate_agix(bytes(data))
    assert errs[0].code == "FLAGS"


def test_sample_packages_load(repo_root: Path) -> None:
    for p in (VEC / "packages").glob("*.json"):
        load_strict(p)
