import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import source_registry


def empty_registry():
    return {
        "schema_version": 1,
        "revision": 0,
        "sources": [],
        "claims": [],
        "evidence": [],
        "decisions": [],
    }


class RegistryStorageTests(unittest.TestCase):
    def test_new_save_can_be_loaded_and_has_a_revision(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            data = empty_registry()

            with self.assertRaises(source_registry.RegistryError):
                source_registry.load_registry(path)
            saved = source_registry.save_registry(path, data)
            loaded = source_registry.load_registry(path)

            self.assertEqual(loaded.data, json.loads(path.read_text(encoding="utf-8")))
            self.assertEqual(saved.data, loaded.data)
            self.assertEqual(saved.revision, loaded.revision)
            self.assertEqual(saved.fingerprint, loaded.fingerprint)
            self.assertIsInstance(loaded.revision, int)
            self.assertTrue(loaded.fingerprint)
            self.assertEqual({item.name for item in Path(tmp).iterdir()},
                             {"sources.json", ".sources.json.lock"})

    def test_stale_snapshot_cannot_overwrite_concurrent_change(self):
        for change in ("revision", "fingerprint"):
            with self.subTest(change=change), TemporaryDirectory() as tmp:
                path = Path(tmp) / "sources.json"
                source_registry.save_registry(path, empty_registry())
                expected = source_registry.load_registry(path)
                current = json.loads(path.read_text(encoding="utf-8"))
                if change == "revision":
                    current["revision"] += 1
                    changed_text = json.dumps(current, ensure_ascii=False)
                else:
                    # A formatting-only edit retains the revision but changes the bytes.
                    changed_text = json.dumps(current, ensure_ascii=False, separators=(",", ":"))
                self.assertNotEqual(changed_text.encode("utf-8"), path.read_bytes())
                path.write_text(changed_text, encoding="utf-8")
                concurrent_bytes = path.read_bytes()

                with self.assertRaises(source_registry.RegistryConflictError):
                    source_registry.save_registry(path, expected.data, expected=expected)

                self.assertEqual(path.read_bytes(), concurrent_bytes)

    def test_corrupt_registry_is_not_overwritten(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            source_registry.save_registry(path, empty_registry())
            expected = source_registry.load_registry(path)
            corrupt_bytes = b'{"schema_version": 1, "revision":'
            path.write_bytes(corrupt_bytes)

            with self.assertRaises(source_registry.RegistryError):
                source_registry.load_registry(path)
            with self.assertRaises(source_registry.RegistryError):
                source_registry.save_registry(path, empty_registry(), expected=expected)

            self.assertEqual(path.read_bytes(), corrupt_bytes)

    def test_newer_schema_is_rejected_without_modifying_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            source_registry.save_registry(path, empty_registry())
            expected = source_registry.load_registry(path)
            newer = empty_registry()
            newer["schema_version"] = 2
            original = json.dumps(newer).encode("utf-8")
            path.write_bytes(original)

            with self.assertRaises(source_registry.UnsupportedSchemaError):
                source_registry.validate_registry(newer)
            with self.assertRaises(source_registry.UnsupportedSchemaError):
                source_registry.load_registry(path)
            inspected = source_registry.load_registry(path, read_only=True)
            self.assertTrue(inspected.read_only)
            self.assertEqual(inspected.data, newer)
            with self.assertRaises(source_registry.UnsupportedSchemaError):
                source_registry.save_registry(path, empty_registry(), expected=inspected)
            with self.assertRaises(source_registry.RegistryError):
                source_registry.save_registry(path, empty_registry(), expected=expected)

            self.assertEqual(path.read_bytes(), original)

    def test_interrupted_replace_preserves_previous_registry(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            source_registry.save_registry(path, empty_registry())
            expected = source_registry.load_registry(path)
            original = path.read_bytes()
            replacement = dict(expected.data)
            replacement["revision"] = expected.revision

            with patch.object(os, "replace", side_effect=OSError("interrupted replace")) as replace:
                with self.assertRaises((source_registry.RegistryError, OSError)):
                    source_registry.save_registry(path, replacement, expected=expected)

            replace.assert_called_once()
            temporary, destination = map(Path, replace.call_args.args)
            self.assertEqual(temporary.parent, path.parent)
            self.assertEqual(destination, path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(source_registry.load_registry(path).data, expected.data)

    def test_parallel_writers_with_same_snapshot_do_not_overwrite_each_other(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            initial = source_registry.save_registry(path, empty_registry())

            def write(tag):
                data = dict(initial.data, tag=tag)
                try:
                    return source_registry.save_registry(path, data, expected=initial)
                except source_registry.RegistryConflictError:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(write, ("first", "second")))
            self.assertEqual(sum(result is not None for result in results), 1)
            self.assertIn(source_registry.load_registry(path).data["tag"], ("first", "second"))

    def test_duplicate_json_keys_are_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            path.write_text('{"schema_version":1,"schema_version":2}', encoding="utf-8")
            with self.assertRaises(source_registry.RegistryValidationError):
                source_registry.load_registry(path)


if __name__ == "__main__":
    unittest.main()
