# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from amiget_repo.release import (
    PrivateKey,
    Release,
    ReleaseError,
    RotationStatement,
    SequenceCheck,
    check_sequence,
    format_signatures,
    generate_key,
    key_id,
    load_private_key,
    parse_public_key,
    parse_release,
    parse_rotation,
    parse_signatures,
    rotation_applicable,
    sign_release,
    verify_signatures,
    write_private_key,
)

VEC = Path(__file__).resolve().parents[1] / "specs" / "vectors" / "release"


def make_release(seq: int = 5, sha: str = "ab" * 32) -> Release:
    return Release(
        "org.amiget.test", seq, f"snapshots/{seq:08d}/index.agix", 1234, sha, "2026-11-28T12:00:00Z"
    )


def test_release_roundtrip() -> None:
    r = make_release()
    b = r.to_bytes()
    assert b.startswith(b"amiget-release: 1\n") and b.endswith(b"\n")
    p = parse_release(b)
    assert (p.sequence, p.snapshot, p.index_sha256) == (5, "snapshots/00000005", "ab" * 32)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.replace(b"amiget-release: 1", b"amiget-release: 2"),
        lambda b: b"repository: x.y\n" + b,
        lambda b: b.replace(b"sequence: 5", b"sequence: 0"),
        lambda b: b.replace(b"sequence: 5", b"sequence: 4294967296"),
        lambda b: b.replace(b"snapshot: snapshots/00000005", b"snapshot: snapshots/00000006"),
        lambda b: b + b"sequence: 6\n",
        lambda b: b.replace(b"\n", b"\r\n"),
        lambda b: b + b"critical-new-thing: 1\n",
        lambda b: b.replace(b"created: 2026-11-28T12:00:00Z", b"created: yesterday"),
        lambda b: b.replace(b"index-size: 1234\n", b""),
        lambda b: b + b"x" * 70000,
        lambda b: b + b"no colon here\n",
    ],
)
def test_release_rejections(mutate) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ReleaseError):
        parse_release(mutate(make_release().to_bytes()))


def test_unknown_keys_and_comments_ignored() -> None:
    b = make_release().to_bytes() + b"# comment\n\nfuture-key: value\n"
    assert parse_release(b).extra == {"future-key": "value"}


def test_sign_verify_tamper() -> None:
    k1, k2 = generate_key(), generate_key()
    data = make_release().to_bytes()
    sig = sign_release(data, [k1, k2])
    assert verify_signatures(data, sig, [k1.public_raw]) == [k1.key_id]
    assert sorted(verify_signatures(data, sig, [k1.public_raw, k2.public_raw])) == sorted(
        [k1.key_id, k2.key_id]
    )
    assert verify_signatures(data + b"x", sig, [k1.public_raw]) == []
    assert verify_signatures(data, sig, [generate_key().public_raw]) == []
    # a signature line with a matching key id but a bad signature does not count
    bad = format_signatures([(k1.key_id, bytes(64))])
    assert verify_signatures(data, bad, [k1.public_raw]) == []


@pytest.mark.parametrize(
    "text",
    [
        b"amiget-signature: 1\n",
        b"amiget-signature: 2\nsignature: 0011223344556677 " + b"00" * 64 + b"\n",
        b"amiget-signature: 1\nsignature: 00112233445566 " + b"00" * 64 + b"\n",
        b"amiget-signature: 1\nsignature: 0011223344556677 " + b"00" * 63 + b"\n",
        b"amiget-signature: 1\nsignature: 0011223344556677  " + b"00" * 64 + b"\n",
        b"amiget-signature: 1\nsignature: 0011223344556677 " + b"0A" * 64 + b"\n",
        b"signature: 0011223344556677 " + b"00" * 64 + b"\n",
    ],
)
def test_malformed_sig_files(text: bytes) -> None:
    with pytest.raises(ReleaseError):
        parse_signatures(text)


def test_key_ids_and_files(tmp_path: Path) -> None:
    k = PrivateKey(bytes(range(32)))
    assert len(k.key_id) == 16 and k.key_id == key_id(k.public_raw)
    assert parse_public_key(k.public_text()) == k.public_raw
    for bad in ["ed25519:" + "AB" * 32, "ed448:" + "ab" * 32, "ed25519:abc"]:
        with pytest.raises(ReleaseError):
            parse_public_key(bad)
    path = tmp_path / "keys" / "dev.key"
    write_private_key(k, path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert load_private_key(path).seed == k.seed
    with pytest.raises(FileExistsError):
        write_private_key(k, path)


def test_sequence_rules() -> None:
    r = make_release(seq=10, sha="cd" * 32)
    assert check_sequence(r, None, None) == SequenceCheck.ACCEPT
    assert check_sequence(r, 9, "ab" * 32) == SequenceCheck.ACCEPT
    assert check_sequence(r, 11, "ab" * 32) == SequenceCheck.ROLLBACK_REJECTED
    assert check_sequence(r, 11, "ab" * 32, allow_rollback=True) == SequenceCheck.ACCEPT
    assert check_sequence(r, 10, "cd" * 32) == SequenceCheck.UP_TO_DATE
    assert check_sequence(r, 10, "ab" * 32) == SequenceCheck.EQUIVOCATION


def test_rotation() -> None:
    k1, k2, k3 = generate_key(), generate_key(), generate_key()
    st = RotationStatement("org.amiget.test", 3, add=[k3.public_raw], revoke=[k1.key_id])
    b = st.to_bytes()
    assert parse_rotation(b).revoke == [k1.key_id]
    # k1 revoking itself and adding k3 alone: refused
    ok, why = rotation_applicable(
        b, sign_release(b, [k1]), [k1.public_raw, k2.public_raw], "org.amiget.test", 2
    )
    assert not ok and "revoke itself" in why
    # co-signed by k2: allowed
    ok, _ = rotation_applicable(
        b, sign_release(b, [k1, k2]), [k1.public_raw, k2.public_raw], "org.amiget.test", 2
    )
    assert ok
    # k2 alone (not revoking itself): allowed
    assert rotation_applicable(
        b, sign_release(b, [k2]), [k1.public_raw, k2.public_raw], "org.amiget.test", 2
    )[0]
    # stale serial / wrong repository / untrusted signer
    assert not rotation_applicable(b, sign_release(b, [k2]), [k2.public_raw], "org.amiget.test", 3)[
        0
    ]
    assert not rotation_applicable(b, sign_release(b, [k2]), [k2.public_raw], "org.other.repo", 0)[
        0
    ]
    assert not rotation_applicable(b, sign_release(b, [k3]), [k2.public_raw], "org.amiget.test", 0)[
        0
    ]
    with pytest.raises(ReleaseError):
        parse_rotation(b"amiget-key-rotation: 1\nrepository: a.b\nserial: 1\n")


def test_release_vectors() -> None:
    trusted = [parse_public_key((VEC / "trusted.key").read_text())]
    rel = (VEC / "release").read_bytes()
    assert verify_signatures(rel, (VEC / "release.sig").read_bytes(), trusted)
    tampered = (VEC / "tampered" / "release").read_bytes()
    parse_release(tampered)  # still well-formed
    assert (
        verify_signatures(tampered, (VEC / "tampered" / "release.sig").read_bytes(), trusted) == []
    )
    rot = (VEC / "rotation-00000001").read_bytes()
    assert rotation_applicable(
        rot, (VEC / "rotation-00000001.sig").read_bytes(), trusted, "org.amiget.test", 0
    )[0]
