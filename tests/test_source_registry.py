"""Bounded schema and relationship tests for the source registry contract."""

from copy import deepcopy
from hashlib import sha256
import unittest

from scripts.source_registry import (
    RegistryValidationError,
    UnsupportedSchemaError,
    fingerprint_text,
    validate_registry,
)


def valid_registry():
    """One linked source, claim, excerpt, and decision using schema version 1."""
    claim_text = "The measured value increased."
    excerpt = "The measured value increased from 2 to 3."
    return {
        "schema_version": 1,
        "revision": 1,
        "sources": [{
            "id": "src-1",
            "type": "article",
            "versions": [{
                "version_id": "ver-1",
                "metadata": {"title": "Measurements"},
                "identity_status": "catalog_verified",
                "identifiers": {},
                "provenance": {},
                "retrieved_at": "2026-11-29T12:00:00Z",
            }],
        }],
        "claims": [{
            "id": "claim-1",
            "paragraph_id": "paragraph-1",
            "text": claim_text,
            "paragraph_sha256": sha256(claim_text.encode("utf-8")).hexdigest(),
        }],
        "evidence": [{
            "id": "evidence-1",
            "source_id": "src-1",
            "version_id": "ver-1",
            "excerpt": excerpt,
            "sha256": sha256(excerpt.encode("utf-8")).hexdigest(),
            "available_scope": "excerpt",
            "locator": {"url": "https://example.org/measurements", "section": "Results"},
            "read_at": "2026-11-29T12:00:00Z",
        }],
        "decisions": [{
            "id": "decision-1",
            "claim_id": "claim-1",
            "source_id": "src-1",
            "version_id": "ver-1",
            "evidence_id": "evidence-1",
            "claim_sha256": sha256(claim_text.encode("utf-8")).hexdigest(),
            "paragraph_sha256": sha256(claim_text.encode("utf-8")).hexdigest(),
            "evidence_sha256": sha256(excerpt.encode("utf-8")).hexdigest(),
            "status": "confirmed",
            "rationale": "The excerpt directly states the change.",
            "provenance": "agent review of saved excerpt",
            "decided_at": "2026-11-29T12:00:00Z",
            "identity_status": "catalog_verified",
        }],
    }


class SourceRegistrySchemaTests(unittest.TestCase):
    def test_text_fingerprint_uses_unicode_nfc(self):
        self.assertEqual(fingerprint_text("e\u0301"), fingerprint_text("\u00e9"))
        self.assertNotEqual(fingerprint_text("word"), fingerprint_text("word "))

    def test_valid_linked_registry(self):
        self.assertIsNone(validate_registry(valid_registry()))

    def test_unsupported_schema_version(self):
        registry = valid_registry()
        registry["schema_version"] = 2
        with self.assertRaises(UnsupportedSchemaError):
            validate_registry(registry)

    def test_duplicate_ids(self):
        for collection in ("sources", "claims", "evidence", "decisions"):
            with self.subTest(collection=collection):
                registry = valid_registry()
                registry[collection].append(deepcopy(registry[collection][0]))
                with self.assertRaises(RegistryValidationError):
                    validate_registry(registry)

        registry = valid_registry()
        registry["sources"][0]["versions"].append(
            deepcopy(registry["sources"][0]["versions"][0])
        )
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)

    def test_broken_registry_references(self):
        cases = (
            ("evidence", "source_id"),
            ("evidence", "version_id"),
            ("decisions", "claim_id"),
            ("decisions", "source_id"),
            ("decisions", "version_id"),
            ("decisions", "evidence_id"),
        )
        for collection, field in cases:
            with self.subTest(collection=collection, field=field):
                registry = valid_registry()
                registry[collection][0][field] = "missing-id"
                with self.assertRaises(RegistryValidationError):
                    validate_registry(registry)

    def test_all_documented_decision_statuses_are_valid(self):
        statuses = (
            "confirmed", "partial", "contradicts", "related",
            "insufficient", "stale", "declined",
        )
        for status in statuses:
            with self.subTest(status=status):
                registry = valid_registry()
                registry["decisions"][0]["status"] = status
                self.assertIsNone(validate_registry(registry))

    def test_unknown_decision_status_is_rejected(self):
        registry = valid_registry()
        registry["decisions"][0]["status"] = "verified"
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)

    def test_evidence_requires_retained_material(self):
        registry = valid_registry()
        del registry["evidence"][0]["excerpt"]
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)

    def test_changed_excerpt_cannot_keep_old_fingerprint(self):
        registry = valid_registry()
        registry["evidence"][0]["excerpt"] = "Different evidence."
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)

    def test_evidence_requires_revisitable_location(self):
        registry = valid_registry()
        registry["evidence"][0]["locator"] = {"section": "Results"}
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)

    def test_invalid_utc_date_is_rejected(self):
        registry = valid_registry()
        registry["sources"][0]["versions"][0]["retrieved_at"] = "2026-99-99T99:99Z"
        with self.assertRaises(RegistryValidationError):
            validate_registry(registry)


if __name__ == "__main__":
    unittest.main()
