import tempfile
import unittest
from pathlib import Path

from carrier_specs.admin import (
    count_documents,
    database_summary,
    detect_changes,
    search_documents,
)
from carrier_specs.pipeline import _build_database


class AdminTests(unittest.TestCase):
    def _document(self, source_path: str, sha256: str) -> dict:
        return {
            "doc_id": sha256 + "0" * (64 - len(sha256)),
            "sha256": sha256,
            "title": Path(source_path).stem,
            "source_path": source_path,
            "carrier": "skt",
            "modified": "2026-01-01",
            "status": "native",
            "pages": [{
                "page": 1,
                "text": "specification text",
                "normalized_text": "specification text",
                "used_ocr": False,
            }],
        }

    def test_database_summary_and_document_search(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"
            _build_database(database, [self._document("SK/spec.pdf", "a" * 64)])

            summary = database_summary(database)
            documents = search_documents(database, "spec", "skt")

        self.assertEqual(summary["document_count"], 1)
        self.assertEqual(summary["chunk_count"], 1)
        self.assertEqual(summary["integrity"], "ok")
        self.assertEqual(summary["carrier_counts"], {"SKT": 1})
        self.assertEqual(summary["average_chunks"], 1)
        self.assertEqual(documents[0]["source_path"], "SK/spec.pdf")

    def test_detect_changes_reports_added_changed_and_deleted_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            changed = source / "changed.pdf"
            added = source / "added.pdf"
            unchanged = source / "unchanged.pdf"
            changed.write_bytes(b"new")
            added.write_bytes(b"added")
            unchanged.write_bytes(b"same")
            database = root / "specs.sqlite3"
            _build_database(database, [
                self._document("changed.pdf", "old"),
                self._document("unchanged.pdf", __import__("hashlib").sha256(b"same").hexdigest()),
                self._document("deleted.pdf", "deleted"),
            ])

            changes = detect_changes(source, database)

        states = {(change["source_path"], change["state"]) for change in changes}
        self.assertEqual(states, {
            ("added.pdf", "추가"),
            ("changed.pdf", "변경"),
            ("deleted.pdf", "삭제"),
        })

    def test_document_search_supports_full_result_count_and_pagination(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"
            documents = [
                dict(
                    self._document(
                        "SK/spec-{:03d}.pdf".format(index),
                        "{:064x}".format(index + 1),
                    ),
                    doc_id="{:016x}{}".format(index + 1, "a" * 48),
                )
                for index in range(205)
            ]
            _build_database(database, documents)

            first_page = search_documents(database, limit=100, offset=0)
            third_page = search_documents(database, limit=100, offset=200)

            self.assertEqual(count_documents(database), 205)
            self.assertEqual(len(first_page), 100)
            self.assertEqual(len(third_page), 5)

    def test_document_search_finds_content_with_page_and_excerpt(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"
            document = self._document("SK/unrelated-name.pdf", "a" * 64)
            document["pages"][0]["text"] = "Unique bearer configuration keyword appears here."
            document["pages"][0]["normalized_text"] = (
                "Unique bearer configuration keyword appears here."
            )
            _build_database(database, [document])

            results = search_documents(
                database, "configuration", "skt", search_content=True
            )
            metadata_only = search_documents(
                database, "configuration", "skt", search_content=False
            )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["match_page"], 1)
        self.assertIn("configur", results[0]["excerpt"].lower())
        self.assertEqual(metadata_only, [])


if __name__ == "__main__":
    unittest.main()
