"""Validated, conflict-aware storage for the verifiable-sources registry.

This module stores evidence and review decisions. It deliberately does not
infer that a source supports a claim from its metadata or DOI.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
DECISION_STATUSES = frozenset({
    "confirmed", "partial", "contradicts", "related", "insufficient", "stale", "declined"
})
IDENTITY_STATUSES = frozenset({
    "publisher_verified", "catalog_verified", "supplied_only", "unresolved"
})


class RegistryError(Exception):
    """The registry could not be read or saved safely."""


class RegistryValidationError(RegistryError):
    """The registry is malformed or contains broken links."""


class UnsupportedSchemaError(RegistryError):
    """This program cannot edit the registry's schema version."""


class RegistryConflictError(RegistryError):
    """The registry changed since the caller loaded it."""


@dataclass(frozen=True)
class RegistrySnapshot:
    data: dict[str, Any]
    revision: int
    fingerprint: str
    read_only: bool = False


def fingerprint_text(value: str) -> str:
    """SHA-256 of Unicode NFC text, used for claims and paragraphs."""
    if not isinstance(value, str):
        raise RegistryValidationError("fingerprinted text must be a string")
    return hashlib.sha256(unicodedata.normalize("NFC", value).encode("utf-8")).hexdigest()


def _object(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RegistryValidationError(f"{where} must be an object")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryValidationError(f"{where} must be a nonempty string")
    return value


def _sha256(value: Any, where: str) -> str:
    value = _text(value, where)
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise RegistryValidationError(f"{where} must be a lowercase SHA-256 digest")
    return value


def _timestamp(value: Any, where: str) -> str:
    value = _text(value, where)
    if not value.endswith("Z") or "T" not in value:
        raise RegistryValidationError(f"{where} must be a UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as error:
        raise RegistryValidationError(f"{where} must be a valid UTC timestamp") from error
    if parsed.tzinfo != timezone.utc:
        raise RegistryValidationError(f"{where} must be a UTC timestamp")
    return value


def _items(data: dict[str, Any], name: str) -> list[dict[str, Any]]:
    value = data.get(name)
    if not isinstance(value, list):
        raise RegistryValidationError(f"{name} must be an array")
    seen: set[str] = set()
    result = []
    for index, item in enumerate(value):
        item = _object(item, f"{name}[{index}]")
        item_id = _text(item.get("id"), f"{name}[{index}].id")
        if item_id in seen:
            raise RegistryValidationError(f"duplicate {name} id: {item_id}")
        seen.add(item_id)
        result.append(item)
    return result


def validate_registry(data: Any) -> None:
    """Check registry v1 and its internal references; raise on the first error."""
    data = _object(data, "registry")
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise UnsupportedSchemaError(f"unsupported registry schema_version: {version!r}")
    revision = data.get("revision")
    if type(revision) is not int or revision < 0:
        raise RegistryValidationError("revision must be a nonnegative integer")

    sources = _items(data, "sources")
    claims = _items(data, "claims")
    evidence = _items(data, "evidence")
    decisions = _items(data, "decisions")
    source_ids = {entry["id"] for entry in sources}
    claim_ids = {entry["id"] for entry in claims}
    evidence_by_id = {entry["id"]: entry for entry in evidence}
    versions: dict[str, str] = {}

    for source in sources:
        _text(source.get("type"), f"source {source['id']}.type")
        source_versions = source.get("versions")
        if not isinstance(source_versions, list) or not source_versions:
            raise RegistryValidationError(f"source {source['id']}.versions must be a nonempty array")
        for index, version in enumerate(source_versions):
            version = _object(version, f"source {source['id']}.versions[{index}]")
            version_id = _text(version.get("version_id"), "version_id")
            if version_id in versions:
                raise RegistryValidationError(f"duplicate version_id: {version_id}")
            versions[version_id] = source["id"]
            metadata = version.get("metadata")
            if not isinstance(metadata, dict):
                raise RegistryValidationError(f"version {version_id}.metadata must be an object")
            if not isinstance(version.get("identifiers"), dict):
                raise RegistryValidationError(f"version {version_id}.identifiers must be an object")
            if not isinstance(version.get("provenance"), dict):
                raise RegistryValidationError(f"version {version_id}.provenance must be an object")
            _timestamp(version.get("retrieved_at"), f"version {version_id}.retrieved_at")
            identity = version.get("identity_status")
            if identity not in IDENTITY_STATUSES:
                raise RegistryValidationError(f"version {version_id}.identity_status is invalid")

    for claim in claims:
        _text(claim.get("paragraph_id"), f"claim {claim['id']}.paragraph_id")
        _text(claim.get("text"), f"claim {claim['id']}.text")
        _sha256(claim.get("paragraph_sha256"), f"claim {claim['id']}.paragraph_sha256")

    for item in evidence:
        source_id = _text(item.get("source_id"), f"evidence {item['id']}.source_id")
        version_id = _text(item.get("version_id"), f"evidence {item['id']}.version_id")
        if source_id not in source_ids or versions.get(version_id) != source_id:
            raise RegistryValidationError(f"evidence {item['id']} refers to an unknown source/version pair")
        _sha256(item.get("sha256"), f"evidence {item['id']}.sha256")
        _text(item.get("available_scope"), f"evidence {item['id']}.available_scope")
        _timestamp(item.get("read_at"), f"evidence {item['id']}.read_at")
        if not isinstance(item.get("locator"), dict):
            raise RegistryValidationError(f"evidence {item['id']}.locator must be an object")
        if not item["locator"]:
            raise RegistryValidationError(f"evidence {item['id']}.locator must identify a location")
        if not any(isinstance(item["locator"].get(key), str) and
                   item["locator"][key].strip() for key in ("url", "path")):
            raise RegistryValidationError(f"evidence {item['id']}.locator needs url or path")
        excerpt = item.get("excerpt")
        snapshot_path = item.get("snapshot_path")
        if excerpt is None and snapshot_path is None:
            raise RegistryValidationError(f"evidence {item['id']} needs an excerpt or snapshot_path")
        if excerpt is not None:
            _text(excerpt, f"evidence {item['id']}.excerpt")
        if snapshot_path is not None:
            _text(snapshot_path, f"evidence {item['id']}.snapshot_path")
        if snapshot_path is None and hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != item["sha256"]:
            raise RegistryValidationError(f"evidence {item['id']}.sha256 differs from excerpt")

    for decision in decisions:
        claim_id = _text(decision.get("claim_id"), f"decision {decision['id']}.claim_id")
        evidence_id = _text(decision.get("evidence_id"), f"decision {decision['id']}.evidence_id")
        if claim_id not in claim_ids or evidence_id not in evidence_by_id:
            raise RegistryValidationError(f"decision {decision['id']} has a broken claim/evidence link")
        item = evidence_by_id[evidence_id]
        if (decision.get("source_id") != item["source_id"] or
                decision.get("version_id") != item["version_id"]):
            raise RegistryValidationError(f"decision {decision['id']} source/version differs from evidence")
        if decision.get("status") not in DECISION_STATUSES:
            raise RegistryValidationError(f"decision {decision['id']}.status is invalid")
        _sha256(decision.get("claim_sha256"), f"decision {decision['id']}.claim_sha256")
        _sha256(decision.get("paragraph_sha256"), f"decision {decision['id']}.paragraph_sha256")
        _sha256(decision.get("evidence_sha256"), f"decision {decision['id']}.evidence_sha256")
        _text(decision.get("rationale"), f"decision {decision['id']}.rationale")
        _text(decision.get("provenance"), f"decision {decision['id']}.provenance")
        _timestamp(decision.get("decided_at"), f"decision {decision['id']}.decided_at")
        if decision.get("identity_status") not in IDENTITY_STATUSES:
            raise RegistryValidationError(f"decision {decision['id']}.identity_status is invalid")


def _read(path: Path, read_only: bool = False) -> tuple[dict[str, Any], str]:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise RegistryError(f"cannot read registry {path}: {error}") from error
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise RegistryValidationError(f"duplicate JSON key in {path}: {key}")
                result[key] = value
            return result

        def reject_constant(value):
            raise RegistryValidationError(f"non-JSON numeric value in {path}: {value}")

        data = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (ValueError, UnicodeError) as error:
        raise RegistryValidationError(f"registry {path} is not valid JSON: {error}") from error
    if read_only and isinstance(data, dict) and type(data.get("schema_version")) is int and data["schema_version"] > SCHEMA_VERSION:
        return data, hashlib.sha256(raw).hexdigest()
    validate_registry(data)
    return data, hashlib.sha256(raw).hexdigest()


def load_registry(path: str | Path, *, read_only: bool = False) -> RegistrySnapshot:
    """Read a registry; read_only also permits inspecting a newer schema."""
    data, fingerprint = _read(Path(path), read_only=read_only)
    newer = data["schema_version"] > SCHEMA_VERSION
    revision = data.get("revision")
    if newer and (type(revision) is not int or revision < 0):
        revision = 0
    return RegistrySnapshot(data, revision, fingerprint, read_only=newer)


@contextmanager
def _write_lock(path: Path):
    """Serialize writers using a persistent sibling lock file.

    OS locks are released when a process dies. The lock file intentionally
    remains: deleting it can let waiting processes lock different inodes.
    """
    lock_path = path.with_name(f".{path.name}.lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def save_registry(
    path: str | Path, data: dict[str, Any], expected: RegistrySnapshot | None = None
) -> RegistrySnapshot:
    """Create or replace a registry after checking the prior revision and bytes.

    Existing registries require a snapshot returned by ``load_registry`` or a
    previous save. The caller passes updated content; this method advances its
    revision by one and never mutates the caller's dictionary.
    """
    path = Path(path)
    if expected is not None and expected.read_only:
        raise UnsupportedSchemaError("a newer registry can only be inspected")
    with _write_lock(path):
        return _save_locked(path, data, expected)


def _save_locked(
    path: Path, data: dict[str, Any], expected: RegistrySnapshot | None
) -> RegistrySnapshot:
    if path.exists():
        if expected is None:
            raise RegistryConflictError("load the existing registry before saving")
        current, fingerprint = _read(path)
        if current["revision"] != expected.revision or fingerprint != expected.fingerprint:
            raise RegistryConflictError("registry changed since it was loaded")
    elif expected is not None:
        raise RegistryConflictError("registry was removed since it was loaded")

    if not isinstance(data, dict):
        raise RegistryValidationError("registry must be an object")
    payload = dict(data)
    payload["revision"] = (expected.revision + 1) if expected else 0
    validate_registry(payload)
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{path.name}.", suffix=".tmp",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        # Detect edits made while the temporary file was written.
        if expected is not None:
            if not path.exists():
                raise RegistryConflictError("registry was removed during save")
            current, fingerprint = _read(path)
            if current["revision"] != expected.revision or fingerprint != expected.fingerprint:
                raise RegistryConflictError("registry changed during save")
        elif path.exists():
            raise RegistryConflictError("registry was created during save")
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return RegistrySnapshot(payload, payload["revision"], hashlib.sha256(encoded).hexdigest())
