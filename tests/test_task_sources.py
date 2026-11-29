import hashlib
import json
import subprocess
import sys
import unicodedata
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "gost_docx.py"


def text_sha256(value):
    normalized = unicodedata.normalize("NFC", value)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def valid_task_and_registry():
    paragraph = "Факт 😀 подтверждён."
    claim = "😀 подтверждён"
    start = paragraph.index(claim)
    end = start + len(claim)
    source_excerpt = "The source confirms the reported fact."
    task = {
        "chapters": [{
            "heading": "1 Метод",
            "paragraphs": [{
                "id": "p-method-1",
                "text": paragraph,
                "claims": [{
                    "id": "claim-fact",
                    "text": claim,
                    "span": [start, end],
                }],
                "citations": [{
                    "id": "citation-fact",
                    "claim_id": "claim-fact",
                    "evidence_id": "evidence-source",
                    "after": end,
                }],
            }],
        }],
    }
    registry = {
        "schema_version": 1,
        "revision": 1,
        "sources": [{
            "id": "source-1",
            "type": "article",
            "versions": [{
                "version_id": "source-1-v1",
                "metadata": {"title": "A source that confirms the fact"},
                "identity_status": "catalog_verified",
                "identifiers": {},
                "provenance": {},
                "retrieved_at": "2026-11-29T12:00:00Z",
            }],
        }],
        "claims": [{
            "id": "claim-fact",
            "paragraph_id": "p-method-1",
            "text": claim,
            "paragraph_sha256": text_sha256(paragraph),
        }],
        "evidence": [{
            "id": "evidence-source",
            "source_id": "source-1",
            "version_id": "source-1-v1",
            "excerpt": source_excerpt,
            "sha256": text_sha256(source_excerpt),
            "available_scope": "excerpt",
            "locator": {"url": "https://example.org/source", "section": "Results"},
            "read_at": "2026-11-29T12:00:00Z",
        }],
        "decisions": [{
            "id": "decision-fact",
            "claim_id": "claim-fact",
            "source_id": "source-1",
            "version_id": "source-1-v1",
            "evidence_id": "evidence-source",
            "claim_sha256": text_sha256(claim),
            "paragraph_sha256": text_sha256(paragraph),
            "evidence_sha256": text_sha256(source_excerpt),
            "status": "confirmed",
            "rationale": "The retained excerpt directly supports the claim.",
            "provenance": "human review of the retained excerpt",
            "decided_at": "2026-11-29T12:00:00Z",
            "identity_status": "catalog_verified",
        }],
    }
    return task, registry


class TaskSourcesTests(unittest.TestCase):
    def write_inputs(self, folder, task=None, registry=None):
        if task is None or registry is None:
            task, registry = valid_task_and_registry()
        task_path = folder / "task.json"
        registry_path = folder / "sources.json"
        task_path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
        registry_path.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
        return task_path, registry_path

    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            cwd=cwd or ROOT,
            capture_output=True,
            text=True,
        )

    def test_valid_claim_and_citation_validate_and_build(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = self.write_inputs(folder)
            output = folder / "report.docx"

            validated = self.run_cli("validate", task, "--sources", registry, "--json")
            self.assertEqual(validated.returncode, 0, validated.stderr)
            self.assertTrue(json.loads(validated.stdout)["ok"])

            built = self.run_cli("build", task, output, "--sources", registry)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertTrue(output.is_file())
            with zipfile.ZipFile(output) as archive:
                document = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("Факт", document)

    def test_missing_paragraph_id_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            del task["chapters"][0]["paragraphs"][0]["id"]
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("paragraph", result.stderr.lower())

    def test_wrong_span_uses_unicode_code_points(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            paragraph = task["chapters"][0]["paragraphs"][0]["text"]
            claim = task["chapters"][0]["paragraphs"][0]["claims"][0]["text"]
            start = paragraph.index(claim)
            task["chapters"][0]["paragraphs"][0]["claims"][0]["span"] = [start, start + len(claim) + 1]
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("span", result.stderr.lower())

    def test_bad_citation_after_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            task["chapters"][0]["paragraphs"][0]["citations"][0]["after"] = 0
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("after", result.stderr.lower())

    def test_missing_evidence_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            registry["evidence"] = []
            registry["decisions"] = []
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("evidence", result.stderr.lower())

    def test_non_confirmed_decision_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            registry["decisions"][0]["status"] = "partial"
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("confirmed", result.stderr.lower())

    def test_decision_for_wrong_source_version_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, registry = valid_task_and_registry()
            registry["decisions"][0]["version_id"] = "different-version"
            task_path, registry_path = self.write_inputs(folder, task, registry)
            result = self.run_cli("validate", task_path, "--sources", registry_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("source/version", result.stderr.lower())

    def test_citations_require_a_registry(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            task, _ = valid_task_and_registry()
            task_path, _ = self.write_inputs(folder, task, valid_task_and_registry()[1])
            result = self.run_cli("validate", task_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--sources", result.stderr)


if __name__ == "__main__":
    unittest.main()
