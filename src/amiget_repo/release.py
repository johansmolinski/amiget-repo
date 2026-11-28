# SPDX-License-Identifier: GPL-3.0-or-later
"""Release manifests, signatures, keys and key rotation (SPEC-002 §3, §4)."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

__all__ = [
    "MAX_RELEASE_SIZE",
    "PrivateKey",
    "Release",
    "ReleaseError",
    "RotationStatement",
    "SequenceCheck",
    "check_sequence",
    "format_public_key",
    "generate_key",
    "key_id",
    "load_private_key",
    "load_public_key_text",
    "parse_public_key",
    "parse_release",
    "parse_rotation",
    "parse_signatures",
    "rotation_applicable",
    "sign_bytes",
    "verify_signatures",
    "write_private_key",
]

MAX_RELEASE_SIZE = 64 * 1024
_KEY_RE = re.compile(r"[a-z0-9-]+\Z")
_IDENTITY_RE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+\Z")
_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX128 = re.compile(r"[0-9a-f]{128}\Z")
_KEYID_RE = re.compile(r"[0-9a-f]{16}\Z")
PRIVATE_PREFIX = "ed25519-seed:"


class ReleaseError(ValueError):
    pass


# --- keys -----------------------------------------------------------------------


def key_id(public_raw: bytes) -> str:
    """First 8 bytes of SHA-256(raw public key), 16 lowercase hex characters."""
    if len(public_raw) != 32:
        raise ReleaseError("Ed25519 public keys are 32 bytes")
    return hashlib.sha256(public_raw).digest()[:8].hex()


def format_public_key(public_raw: bytes) -> str:
    return "ed25519:" + public_raw.hex()


def parse_public_key(text: str) -> bytes:
    text = text.strip()
    if not text.startswith("ed25519:") or not _HEX64.match(text[8:]):
        raise ReleaseError("public key must be 'ed25519:<64 lowercase hex>'")
    return bytes.fromhex(text[8:])


def load_public_key_text(path: Path) -> bytes:
    for line in path.read_text(encoding="ascii").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return parse_public_key(line)
    raise ReleaseError(f"{path}: no public key found")


@dataclass(frozen=True)
class PrivateKey:
    seed: bytes

    @property
    def _key(self) -> Ed25519PrivateKey:
        return Ed25519PrivateKey.from_private_bytes(self.seed)

    @property
    def public_raw(self) -> bytes:
        return self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @property
    def key_id(self) -> str:
        return key_id(self.public_raw)

    def public_text(self) -> str:
        return format_public_key(self.public_raw)

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)


def generate_key() -> PrivateKey:
    return PrivateKey(os.urandom(32))


def write_private_key(key: PrivateKey, path: Path, overwrite: bool = False) -> None:
    """Write ``ed25519-seed:<hex>`` with mode 0600 (refuses to overwrite by default)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if overwrite else os.O_EXCL)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write("# amiget-repo Ed25519 private key. KEEP SECRET.\n")
        f.write(f"# public: {key.public_text()}  keyid: {key.key_id}\n")
        f.write(PRIVATE_PREFIX + key.seed.hex() + "\n")
    os.chmod(path, 0o600)


def load_private_key(path: Path) -> PrivateKey:
    for line in path.read_text(encoding="ascii").splitlines():
        line = line.strip()
        if line.startswith(PRIVATE_PREFIX):
            h = line[len(PRIVATE_PREFIX) :]
            if not _HEX64.match(h):
                break
            return PrivateKey(bytes.fromhex(h))
    raise ReleaseError(f"{path}: not an amiget-repo private key file")


def sign_bytes(key: PrivateKey, data: bytes) -> bytes:
    return key.sign(data)


def verify_raw(public_raw: bytes, signature: bytes, data: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


# --- line-oriented files ----------------------------------------------------------


def _parse_lines(
    data: bytes, first_key: str, repeatable: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    if len(data) > MAX_RELEASE_SIZE:
        raise ReleaseError("file larger than 64 KiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReleaseError("not UTF-8") from None
    if "\r" in text:
        raise ReleaseError("CR characters are not allowed (LF line endings only)")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for n, line in enumerate(lines):
        if n > 0 and (line == "" or line.startswith("#")):
            continue
        if ": " not in line:
            raise ReleaseError(f"line {n + 1}: expected 'key: value'")
        key, value = line.split(": ", 1)
        if not _KEY_RE.match(key):
            raise ReleaseError(f"line {n + 1}: invalid key {key!r}")
        if key in seen and key not in repeatable:
            raise ReleaseError(f"line {n + 1}: duplicate key {key!r}")
        seen.add(key)
        if n == 0 and key != first_key:
            raise ReleaseError(f"first line must be '{first_key}: 1'")
        out.append((key, value))
    if not out:
        raise ReleaseError("empty file")
    if out[0] != (first_key, "1"):
        raise ReleaseError(f"unsupported {first_key} format {out[0][1]!r}")
    return out


# --- release manifest --------------------------------------------------------------


def utc_timestamp(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(s: str) -> datetime:
    if not _TS_RE.match(s):
        raise ReleaseError(f"invalid timestamp {s!r} (want YYYY-MM-DDTHH:MM:SSZ)")
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


KNOWN_RELEASE_KEYS = (
    "amiget-release",
    "repository",
    "sequence",
    "snapshot",
    "index",
    "index-size",
    "index-sha256",
    "created",
    "valid-until",
    "key-rotation",
)


@dataclass
class Release:
    repository: str
    sequence: int
    index: str
    index_size: int
    index_sha256: str
    created: str
    valid_until: str | None = None
    key_rotation: str | None = None
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def snapshot(self) -> str:
        return f"snapshots/{self.sequence:08d}"

    def to_bytes(self) -> bytes:
        self.check()
        lines = [
            "amiget-release: 1",
            f"repository: {self.repository}",
            f"sequence: {self.sequence}",
            f"snapshot: {self.snapshot}",
            f"index: {self.index}",
            f"index-size: {self.index_size}",
            f"index-sha256: {self.index_sha256}",
            f"created: {self.created}",
        ]
        if self.valid_until:
            lines.append(f"valid-until: {self.valid_until}")
        if self.key_rotation:
            lines.append(f"key-rotation: {self.key_rotation}")
        for k in sorted(self.extra):
            lines.append(f"{k}: {self.extra[k]}")
        data = ("\n".join(lines) + "\n").encode("utf-8")
        if len(data) > MAX_RELEASE_SIZE:
            raise ReleaseError("release larger than 64 KiB")
        return data

    def check(self) -> None:
        if not _IDENTITY_RE.match(self.repository):
            raise ReleaseError(f"invalid repository identity {self.repository!r}")
        if not 1 <= self.sequence <= 0xFFFFFFFF:
            raise ReleaseError("sequence must be in 1..4294967295")
        if not _HEX64.match(self.index_sha256):
            raise ReleaseError("index-sha256 must be 64 lowercase hex characters")
        if self.index_size < 0:
            raise ReleaseError("index-size must be non-negative")
        if not self.index or self.index.startswith("/") or ".." in self.index.split("/"):
            raise ReleaseError("index must be a relative path")
        parse_timestamp(self.created)
        if self.valid_until:
            parse_timestamp(self.valid_until)
        for k, v in self.extra.items():
            if k in KNOWN_RELEASE_KEYS or not _KEY_RE.match(k) or "\n" in v:
                raise ReleaseError(f"invalid extra key {k!r}")


def parse_release(data: bytes, understood_critical: tuple[str, ...] = ()) -> Release:
    pairs = dict(_parse_lines(data, "amiget-release"))
    for k in pairs:
        if k.startswith("critical-") and k not in understood_critical:
            raise ReleaseError(f"unsupported critical key {k!r}")
    for req in (
        "repository",
        "sequence",
        "snapshot",
        "index",
        "index-size",
        "index-sha256",
        "created",
    ):
        if req not in pairs:
            raise ReleaseError(f"missing required key {req!r}")
    seq_s = pairs["sequence"]
    if not re.fullmatch(r"[1-9][0-9]{0,9}", seq_s) or int(seq_s) > 0xFFFFFFFF:
        raise ReleaseError(f"invalid sequence {seq_s!r}")
    seq = int(seq_s)
    if pairs["snapshot"] != f"snapshots/{seq:08d}":
        raise ReleaseError("snapshot digits must equal the sequence")
    if not re.fullmatch(r"[0-9]{1,10}", pairs["index-size"]):
        raise ReleaseError("invalid index-size")
    extra = {k: v for k, v in pairs.items() if k not in KNOWN_RELEASE_KEYS}
    rel = Release(
        repository=pairs["repository"],
        sequence=seq,
        index=pairs["index"],
        index_size=int(pairs["index-size"]),
        index_sha256=pairs["index-sha256"],
        created=pairs["created"],
        valid_until=pairs.get("valid-until"),
        key_rotation=pairs.get("key-rotation"),
        extra=extra,
    )
    rel.check()
    return rel


# --- signatures ----------------------------------------------------------------------


def format_signatures(sigs: list[tuple[str, bytes]]) -> bytes:
    lines = ["amiget-signature: 1"]
    for kid, sig in sigs:
        if not _KEYID_RE.match(kid) or len(sig) != 64:
            raise ReleaseError("invalid signature entry")
        lines.append(f"signature: {kid} {sig.hex()}")
    return ("\n".join(lines) + "\n").encode("ascii")


def parse_signatures(data: bytes) -> list[tuple[str, bytes]]:
    """Parse ``release.sig``; any malformed line rejects the whole file."""
    pairs = _parse_lines(data, "amiget-signature", repeatable=("signature",))
    out: list[tuple[str, bytes]] = []
    for k, v in pairs[1:]:
        if k != "signature":
            continue  # unknown keys are ignored like in release
        parts = v.split(" ")
        if len(parts) != 2 or not _KEYID_RE.match(parts[0]) or not _HEX128.match(parts[1]):
            raise ReleaseError(f"malformed signature line {v!r}")
        out.append((parts[0], bytes.fromhex(parts[1])))
    if not out:
        raise ReleaseError("no signature lines")
    return out


def sign_release(release_bytes: bytes, keys: list[PrivateKey]) -> bytes:
    return format_signatures([(k.key_id, k.sign(release_bytes)) for k in keys])


def verify_signatures(data: bytes, sig_file: bytes, trusted: list[bytes]) -> list[str]:
    """Return the key IDs of trusted keys with a valid signature (may be empty).

    Raises :class:`ReleaseError` if the signature file is malformed.
    """
    sigs = parse_signatures(sig_file)
    by_id = {key_id(k): k for k in trusted}
    good: list[str] = []
    for kid, sig in sigs:
        pub = by_id.get(kid)
        if pub is None:
            continue  # unknown keys are ignored
        if verify_raw(pub, sig, data) and kid not in good:
            good.append(kid)
    return good


# --- sequence / rollback (SPEC-002 §4.4) -------------------------------------------------


class SequenceCheck:
    ACCEPT = "ACCEPT"
    UP_TO_DATE = "UP_TO_DATE"
    ROLLBACK_REJECTED = "ROLLBACK_REJECTED"
    EQUIVOCATION = "EQUIVOCATION"


def check_sequence(
    release: Release,
    last_sequence: int | None,
    last_index_sha256: str | None,
    allow_rollback: bool = False,
) -> str:
    if last_sequence is None:
        return SequenceCheck.ACCEPT
    if release.sequence < last_sequence:
        return SequenceCheck.ACCEPT if allow_rollback else SequenceCheck.ROLLBACK_REJECTED
    if release.sequence == last_sequence:
        if release.index_sha256 == last_index_sha256:
            return SequenceCheck.UP_TO_DATE
        return SequenceCheck.EQUIVOCATION
    return SequenceCheck.ACCEPT


# --- key rotation statements (SPEC-002 §4.3) -------------------------------------------


@dataclass
class RotationStatement:
    repository: str
    serial: int
    add: list[bytes] = field(default_factory=list)
    revoke: list[str] = field(default_factory=list)

    def to_bytes(self) -> bytes:
        if not _IDENTITY_RE.match(self.repository):
            raise ReleaseError("invalid repository identity")
        if not 1 <= self.serial <= 99999999:
            raise ReleaseError("serial must be in 1..99999999")
        if not self.add and not self.revoke:
            raise ReleaseError("a rotation statement needs at least one add or revoke")
        lines = [
            "amiget-key-rotation: 1",
            f"repository: {self.repository}",
            f"serial: {self.serial}",
        ]
        lines += [f"add: {format_public_key(k)}" for k in self.add]
        lines += [f"revoke: {k}" for k in self.revoke]
        return ("\n".join(lines) + "\n").encode("ascii")

    def filename(self) -> str:
        return f"rotation-{self.serial:08d}"


def parse_rotation(data: bytes) -> RotationStatement:
    pairs = _parse_lines(data, "amiget-key-rotation", repeatable=("add", "revoke"))
    d: dict[str, str] = {}
    adds: list[bytes] = []
    revokes: list[str] = []
    for k, v in pairs[1:]:
        if k == "add":
            adds.append(parse_public_key(v))
        elif k == "revoke":
            if not _KEYID_RE.match(v):
                raise ReleaseError(f"invalid key id {v!r}")
            revokes.append(v)
        elif k.startswith("critical-"):
            raise ReleaseError(f"unsupported critical key {k!r}")
        else:
            d[k] = v
    if "repository" not in d or "serial" not in d:
        raise ReleaseError("rotation statement needs repository and serial")
    if not re.fullmatch(r"[1-9][0-9]{0,7}", d["serial"]):
        raise ReleaseError("invalid serial")
    if not adds and not revokes:
        raise ReleaseError("rotation statement has no add/revoke")
    st = RotationStatement(d["repository"], int(d["serial"]), adds, revokes)
    if not _IDENTITY_RE.match(st.repository):
        raise ReleaseError("invalid repository identity")
    return st


def rotation_applicable(
    statement_bytes: bytes,
    sig_file: bytes,
    trusted: list[bytes],
    repository: str,
    last_serial: int,
) -> tuple[bool, str]:
    """Decide whether a rotation statement may be applied (SPEC-002 §4.3)."""
    st = parse_rotation(statement_bytes)
    if st.repository != repository:
        return False, "statement is for a different repository"
    if st.serial <= last_serial:
        return (
            False,
            f"serial {st.serial} is not greater than the last applied serial {last_serial}",
        )
    signers = verify_signatures(statement_bytes, sig_file, trusted)
    if not signers:
        return False, "not signed by a currently trusted key"
    if st.add and any(s in st.revoke for s in signers) and len(signers) < 2:
        return (
            False,
            "a key may not revoke itself and add a replacement unless another trusted key also signs",
        )
    return True, "ok"
