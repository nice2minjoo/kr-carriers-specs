import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import fitz

from carrier_specs.pipeline import (
    DocumentProcessingError,
    _build_database,
    _build_markdown,
    _carrier_for_path,
    _extract_pdf,
    _normalize_text,
    _ocr_page,
    _split_text,
    run_pipeline,
)


class PipelineTests(unittest.TestCase):
    def test_normalize_text_joins_wrapped_sentences_but_preserves_structure(self):
        source = (
            "이 문장은 PDF에서 중간에\n"
            "줄바꿈되어 추출되었습니다.\n"
            "1. 다음 항목은 유지합니다.\n"
            "두 번째 문장입니다.\n\n"
            "열 A | 열 B\n"
            "값 1 | 값 2\n"
            "문장 다음에 나오는 표식\n"
            "12\n"
            "자동 수신 거절\n"
            "자동 수신 거절 설정을 관리합니다."
        )

        normalized = _normalize_text(source)

        self.assertIn("이 문장은 PDF에서 중간에 줄바꿈되어 추출되었습니다.", normalized)
        self.assertIn("1. 다음 항목은 유지합니다.\n두 번째 문장입니다.", normalized)
        self.assertIn("두 번째 문장입니다.\n\n열 A | 열 B", normalized)
        self.assertIn("열 A | 열 B\n값 1 | 값 2", normalized)
        self.assertIn("문장 다음에 나오는 표식\n12", normalized)
        self.assertIn("자동 수신 거절\n자동 수신 거절 설정을 관리합니다.", normalized)

    def test_split_text_keeps_content_and_limits_chunk_size(self):
        text = ("규격 문장입니다.\n" * 300).strip()
        chunks = _split_text(text, chunk_size=300, overlap=30)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 300 for chunk in chunks))
        self.assertIn("규격 문장입니다.", "\n".join(chunks))

    def test_database_contains_searchable_chunks_with_page_sources(self):
        document = {
            "doc_id": "b" * 64,
            "sha256": "a" * 64,
            "title": "시험 규격",
            "source_path": "통신사/시험 규격.pdf",
            "carrier": "kt",
            "modified": "2026-01-01",
            "status": "native",
            "pages": [{
                "page": 7,
                "text": "시험 규격\n검색어 123",
                "normalized_text": "시험 규격 검색어 123",
                "used_ocr": False,
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"
            chunk_count = _build_database(database, [document])

            self.assertEqual(chunk_count, 1)
            with closing(sqlite3.connect(str(database))) as connection:
                result = connection.execute(
                    """
                    SELECT c.document_id, c.page_number, c.text
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.rowid
                    WHERE chunks_fts MATCH '검색어'
                    """
                ).fetchone()
                document = connection.execute(
                    "SELECT id, path, carrier, source_path FROM documents"
                ).fetchone()

        self.assertIsNotNone(result)
        self.assertEqual(result[0], 1)
        self.assertEqual(result[1], 7)
        self.assertEqual(result[2], "시험 규격 검색어 123")
        self.assertEqual(document, (1, "통신사/시험 규격.md", "KT", "통신사/시험 규격.pdf"))

    def test_run_pipeline_creates_outputs_for_native_text_pdf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "incoming"
            output = root / "output"
            source.mkdir()
            pdf_path = source / "spec.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "This native text specification contains enough text to avoid OCR.",
                )
                pdf.save(str(pdf_path))

            progress = mock.Mock()
            report = run_pipeline(str(source), str(output), on_progress=progress)

            self.assertTrue(report["database_updated"])
            self.assertEqual(report["processed_count"], 1)
            progress.assert_called_with(1, 1, "완료")
            self.assertTrue(Path(report["database_path"]).is_file())
            self.assertRegex(Path(report["database_path"]).name, r"^specs_\d{8}_\d{6}\.sqlite3$")
            markdown_files = list((output / "markdown").glob("*.md"))
            self.assertEqual(len(markdown_files), 1)
            markdown = markdown_files[0].read_text(encoding="utf-8")
            self.assertIn("status: native", markdown)
            self.assertIn("## p.1", markdown)
            self.assertIn("### 정리본", markdown)
            self.assertIn("### 원문 추출", markdown)
            self.assertNotIn("\n| --- |", markdown)
            self.assertEqual(len(list((output / "structured").glob("*.json"))), 1)

    def test_run_pipeline_preserves_source_folder_structure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "incoming"
            nested_source = source / "SK" / "subfolder"
            output = root / "output"
            nested_source.mkdir(parents=True)
            pdf_path = nested_source / "spec.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "This native text specification contains enough text to avoid OCR.",
                )
                pdf.save(str(pdf_path))

            report = run_pipeline(str(source), str(output))

            markdown_files = list((output / "markdown" / "SK" / "subfolder").glob("*.md"))
            structured_files = list((output / "structured" / "SK" / "subfolder").glob("*.json"))
            self.assertEqual(report["processed_count"], 1)
            self.assertEqual(len(markdown_files), 1)
            self.assertEqual(len(structured_files), 1)
            self.assertFalse(list((output / "markdown").glob("*.md")))
            markdown = markdown_files[0].read_text(encoding="utf-8")
            self.assertIn("carrier: skt", markdown)
            self.assertIn('source_path: "SK/subfolder/spec.pdf"', markdown)
            structured = json.loads(structured_files[0].read_text(encoding="utf-8"))
            self.assertEqual(structured["carrier"], "skt")
            self.assertEqual(structured["source_path"], "SK/subfolder/spec.pdf")
            with closing(sqlite3.connect(report["database_path"])) as connection:
                document = connection.execute(
                    "SELECT carrier, source_path FROM documents"
                ).fetchone()
            self.assertEqual(document, ("SKT", "SK/subfolder/spec.pdf"))

    def test_word_files_use_temporary_pdf_and_reuse_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "incoming"
            folder = source / "KT"
            folder.mkdir(parents=True)
            for name in ("spec.doc", "spec.docx"):
                (folder / name).write_bytes(b"synthetic " + name.encode("ascii"))
            (folder / "~$spec.docx").write_bytes(b"Word lock file")
            output = root / "output"
            temporary_pdfs = []

            def convert(command, **kwargs):
                temporary_pdf = Path(command[command.index("-PdfPath") + 1])
                temporary_pdfs.append(temporary_pdf)
                self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with fitz.open() as pdf:
                    page = pdf.new_page()
                    page.insert_text((72, 72), "A Word document converted to PDF for extraction.")
                    pdf.save(str(temporary_pdf))
                return mock.Mock(returncode=0, stderr=b"")

            with mock.patch("carrier_specs.pipeline.shutil.which", return_value="powershell.exe"), \
                 mock.patch("carrier_specs.pipeline.subprocess.run", side_effect=convert) as run:
                report = run_pipeline(str(source), str(output))
                self.assertEqual(report["document_count"], 2)
                self.assertEqual(report["pdf_count"], 0)
                self.assertEqual(report["processed_count"], 2)
                self.assertTrue(report["database_updated"])
                self.assertEqual(run.call_count, 2)
                self.assertTrue(all(not path.exists() for path in temporary_pdfs))
                run_pipeline(str(source), str(output))
                self.assertEqual(run.call_count, 2)

            markdown = list((output / "markdown" / "KT").glob("*.md"))
            self.assertEqual(len(markdown), 2)
            self.assertFalse(list(output.rglob("*.pdf")))
            with closing(sqlite3.connect(report["database_path"])) as connection:
                rows = connection.execute(
                    "SELECT d.source_path, d.carrier, c.page_number, c.text "
                    "FROM documents d JOIN chunks c ON c.document_id = d.id ORDER BY d.source_path"
                ).fetchall()
            self.assertEqual([row[:3] for row in rows], [
                ("KT/spec.doc", "KT", 1), ("KT/spec.docx", "KT", 1),
            ])
            self.assertTrue(all("Word document" in row[3] for row in rows))

    def test_word_conversion_error_preserves_database_and_cleans_temporary_pdf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            (source / "broken.docx").write_bytes(b"test")
            database = output / "specs.sqlite3"
            database.write_bytes(b"existing database")
            temporary_pdfs = []

            def fail(command, **kwargs):
                temporary_pdf = Path(command[command.index("-PdfPath") + 1])
                temporary_pdf.write_bytes(b"partial")
                temporary_pdfs.append(temporary_pdf)
                return mock.Mock(returncode=1, stderr=b"Word failure")

            with mock.patch("carrier_specs.pipeline.shutil.which", return_value="powershell.exe"), \
                 mock.patch("carrier_specs.pipeline.subprocess.run", side_effect=fail):
                report = run_pipeline(str(source), str(output))
            self.assertFalse(report["database_updated"])
            self.assertIn("Word failure", report["errors"][0]["message"])
            self.assertEqual(database.read_bytes(), b"existing database")
            self.assertTrue(all(not path.exists() for path in temporary_pdfs))

    def test_short_native_heading_does_not_trigger_ocr(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "heading.pdf"
            image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
            image.clear_with(255)
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text((72, 72), "I. LTE")
                page.insert_image(fitz.Rect(20, 100, 30, 110), stream=image.tobytes("png"))
                pdf.save(str(pdf_path))

            result = _extract_pdf(pdf_path, "missing-tesseract.exe", "kor+eng")

        self.assertIn("I. LTE", result["pages"][0]["text"])
        self.assertFalse(result["pages"][0]["used_ocr"])

    def test_native_text_preserves_pdf_object_order(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "reading-order.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text((72, 150), "Second visually")
                page.insert_text((72, 50), "First visually")
                pdf.save(str(pdf_path))

            result = _extract_pdf(pdf_path, "", "kor+eng")

        text = result["pages"][0]["text"]
        self.assertLess(text.index("Second visually"), text.index("First visually"))

    def test_encrypted_pdf_accepts_password_and_rejects_wrong_password(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "protected.pdf"
            password = "carrier-specs"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "This protected PDF contains enough native text to avoid OCR extraction.",
                )
                pdf.save(
                    str(pdf_path),
                    encryption=fitz.PDF_ENCRYPT_AES_256,
                    owner_pw=password,
                    user_pw=password,
                )

            result = _extract_pdf(pdf_path, "", "kor+eng", password)
            with self.assertRaisesRegex(DocumentProcessingError, "암호가 올바르지"):
                _extract_pdf(pdf_path, "", "kor+eng", "wrong-password")

        self.assertIn("protected PDF", result["pages"][0]["text"])

    def test_blank_page_is_preserved_without_ocr(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "blank.pdf"
            with fitz.open() as pdf:
                pdf.new_page()
                pdf.save(str(path))
            result = _extract_pdf(path, "missing-tesseract.exe", "kor+eng")

        page = result["pages"][0]
        self.assertEqual(page["page"], 1)
        self.assertEqual(page["text"], "")
        self.assertFalse(page["used_ocr"])
        self.assertIn("빈 페이지", page["warnings"][0])

    def test_graphical_page_with_empty_ocr_is_reported_as_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
                image.clear_with(255)
                page.insert_image(page.rect, stream=image.tobytes("png"))
                pdf.save(str(path))
            with mock.patch("carrier_specs.pipeline._ocr_page", return_value=""):
                with self.assertRaisesRegex(DocumentProcessingError, "텍스트를 추출하지 못했습니다"):
                    _extract_pdf(path, "unused", "kor+eng")

    def test_image_ocr_supplements_and_preserves_short_native_text(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "mixed.pdf"
            image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 100), False)
            image.clear_with(255)
            with fitz.open() as pdf:
                page = pdf.new_page(width=400, height=500)
                page.insert_text((72, 50), "I. LTE")
                page.insert_image(fitz.Rect(20, 100, 380, 480), stream=image.tobytes("png"))
                pdf.save(str(pdf_path))

            with mock.patch(
                "carrier_specs.pipeline._ocr_page",
                return_value="I. LTE\nImage-only specification text",
            ) as ocr:
                result = _extract_pdf(pdf_path, "", "kor+eng")

        self.assertTrue(result["pages"][0]["used_ocr"])
        self.assertIn("I. LTE", result["pages"][0]["text"])
        self.assertIn("Image-only specification text", result["pages"][0]["text"])
        self.assertFalse(ocr.call_args[1]["full"])

    def test_full_page_ocr_uses_tesseract_psm_three(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "tesseract.exe"
            executable.write_bytes(b"test executable placeholder")
            with fitz.open() as pdf:
                page = pdf.new_page()
                with mock.patch(
                    "carrier_specs.pipeline.subprocess.run",
                    return_value=mock.Mock(returncode=0, stdout=b"recognized", stderr=b""),
                ) as run:
                    text = _ocr_page(page, str(executable), "kor+eng", full=True)

        command = run.call_args[0][0]
        self.assertEqual(text, "recognized")
        self.assertEqual(command[command.index("--psm") + 1], "3")
        self.assertEqual(
            run.call_args.kwargs["creationflags"],
            getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def test_ocr_prefers_tessdata_bundled_with_tesseract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "tesseract.exe"
            executable.write_bytes(b"test executable placeholder")
            tessdata = root / "tessdata_best"
            tessdata.mkdir()
            with fitz.open() as pdf:
                page = pdf.new_page()
                with mock.patch(
                    "carrier_specs.pipeline.subprocess.run",
                    return_value=mock.Mock(returncode=0, stdout=b"recognized", stderr=b""),
                ) as run:
                    _ocr_page(page, str(executable), "kor+eng", full=True)

        command = run.call_args[0][0]
        self.assertEqual(command[command.index("--tessdata-dir") + 1], str(tessdata))

    def test_markdown_uses_page_frontmatter_and_ocr_status(self):
        markdown = _build_markdown(
            "시험 규격",
            "SK/spec.pdf",
            "2026-06-15",
            "skt",
            [{"page": 1, "text": "본문", "used_ocr": True, "warnings": []}],
        )

        self.assertIn('title: "시험 규격"', markdown)
        self.assertIn("carrier: skt", markdown)
        self.assertIn("status: ocr", markdown)
        self.assertIn("## p.1", markdown)

    def test_carrier_is_inferred_from_relative_path(self):
        self.assertEqual(_carrier_for_path("SK/spec.pdf"), "skt")
        self.assertEqual(_carrier_for_path("KT/spec.pdf"), "kt")
        self.assertEqual(_carrier_for_path("LGU+/spec.pdf"), "lgu")

    def test_database_keeps_identical_files_at_distinct_paths(self):
        common = {
            "sha256": "a" * 64,
            "carrier": "common",
            "modified": "2026-01-01",
            "status": "native",
            "pages": [{"page": 1, "text": "same content", "used_ocr": False}],
        }
        documents = [
            dict(common, doc_id="b" * 64, title="one", source_path="one.pdf"),
            dict(common, doc_id="c" * 64, title="two", source_path="sub/two.pdf"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"

            _build_database(database, documents)

            with closing(sqlite3.connect(str(database))) as connection:
                count = connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        self.assertEqual(count, 2)

    def test_database_supports_existing_mcp_server_queries(self):
        document = {
            "doc_id": "b" * 64,
            "sha256": "a" * 64,
            "title": "시험 규격",
            "path": "KT/시험 규격.md",
            "source_path": "KT/시험 규격.pdf",
            "carrier": "kt",
            "modified": "2026-01-01",
            "status": "native",
            "size_bytes": 123,
            "pages": [{
                "page": 7,
                "text": "VoLTE bearer configuration specification",
                "normalized_text": "VoLTE bearer configuration specification",
                "used_ocr": False,
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "carrier_specs.sqlite"
            _build_database(database, [document])
            with closing(sqlite3.connect(str(database))) as connection:
                search = connection.execute(
                    """
                    SELECT d.title, d.carrier, d.path, c.page_number, c.text
                    FROM chunks c
                    JOIN documents d ON d.id = c.document_id
                    WHERE c.text LIKE ?
                    LIMIT 8
                    """,
                    ("%VoLTE%",),
                ).fetchone()
                listed = connection.execute(
                    "SELECT title, carrier, path, pages, modified, duplicate_group, keep "
                    "FROM documents"
                ).fetchone()
                page = connection.execute(
                    """
                    SELECT text FROM chunks
                    WHERE document_id = (
                        SELECT id FROM documents WHERE path = ?
                    ) AND page_number = ?
                    """,
                    ("KT/시험 규격.md", 7),
                ).fetchone()

        self.assertEqual(search[0:4], ("시험 규격", "KT", "KT/시험 규격.md", 7))
        self.assertEqual(listed[0:3], ("시험 규격", "KT", "KT/시험 규격.md"))
        self.assertIn("VoLTE", page[0])

    def test_rebuilding_database_does_not_accumulate_rows_or_file_size(self):
        document = {
            "doc_id": "b" * 64,
            "sha256": "a" * 64,
            "title": "시험 규격",
            "source_path": "KT/spec.pdf",
            "carrier": "kt",
            "modified": "2026-01-01",
            "status": "native",
            "pages": [{
                "page": 1,
                "text": "반복 생성해도 동일한 문서와 청크만 유지합니다.",
                "normalized_text": "반복 생성해도 동일한 문서와 청크만 유지합니다.",
                "used_ocr": False,
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "specs.sqlite3"
            _build_database(database, [document])
            first_size = database.stat().st_size
            _build_database(database, [document])
            second_size = database.stat().st_size
            with closing(sqlite3.connect(str(database))) as connection:
                counts = (
                    connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
                    connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                )
                shadow_tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE name LIKE 'chunks_fts_%'"
                    )
                }

        self.assertEqual(counts, (1, 1))
        self.assertEqual(second_size, first_size)
        self.assertNotIn("chunks_fts_content", shadow_tables)

    def test_failed_pdf_does_not_replace_existing_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "incoming"
            output = root / "output"
            source.mkdir()
            output.mkdir()
            (source / "broken.pdf").write_bytes(b"not a PDF")
            database = output / "specs.sqlite3"
            database.write_bytes(b"existing database")

            progress = mock.Mock()
            log = mock.Mock()
            report = run_pipeline(str(source), str(output), on_progress=progress, on_log=log)

            self.assertFalse(report["database_updated"])
            self.assertEqual(len(report["errors"]), 1)
            self.assertEqual(database.read_bytes(), b"existing database")
            progress.assert_called_with(1, 1, "완료")
            self.assertTrue(any("기존 DB를 유지" in call.args[0] for call in log.call_args_list))

            database.unlink()
            log.reset_mock()
            report = run_pipeline(str(source), str(output), on_log=log)
            self.assertFalse(report["database_updated"])
            self.assertTrue(any("DB를 생성하지 않았습니다" in call.args[0] for call in log.call_args_list))

    def test_partial_database_is_created_when_some_documents_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "This native text specification contains enough text for extraction.",
                )
                pdf.save(str(source / "valid.pdf"))
            (source / "broken.pdf").write_bytes(b"not a PDF")

            log = mock.Mock()
            report = run_pipeline(str(source), str(output), on_log=log)

            self.assertTrue(report["database_updated"])
            self.assertEqual(report["processed_count"], 1)
            self.assertEqual(len(report["errors"]), 1)
            self.assertTrue(Path(report["database_path"]).is_file())
            self.assertTrue(any("부분 DB를 생성" in call.args[0] for call in log.call_args_list))
            with closing(sqlite3.connect(report["database_path"])) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)

            first_snapshot = Path(report["database_path"])
            (source / "second.pdf").write_bytes((source / "valid.pdf").read_bytes())
            with mock.patch(
                "carrier_specs.pipeline.new_database_path",
                return_value=output / "specs_20260101_120001.sqlite3",
            ):
                next_report = run_pipeline(str(source), str(output), on_log=log)
            self.assertTrue(next_report["database_updated"])
            self.assertEqual(next_report["excluded_count"], 1)
            self.assertTrue(first_snapshot.is_file())

    def test_successive_runs_create_new_database_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "This native text specification contains enough text for extraction.",
                )
                pdf.save(str(source / "spec.pdf"))

            first = run_pipeline(str(source), str(output))
            first_path = Path(first["database_path"])
            first_bytes = first_path.read_bytes()
            with mock.patch(
                "carrier_specs.pipeline.new_database_path",
                return_value=output / "specs_20260101_120000.sqlite3",
            ):
                second = run_pipeline(str(source), str(output))

            self.assertTrue(first_path.is_file())
            self.assertTrue(Path(second["database_path"]).is_file())
            self.assertNotEqual(first_path, Path(second["database_path"]))
            self.assertEqual(first_path.read_bytes(), first_bytes)

    def test_scanned_page_without_tesseract_does_not_replace_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "incoming"
            output = root / "output"
            source.mkdir()
            output.mkdir()
            with fitz.open() as pdf:
                page = pdf.new_page()
                image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
                image.clear_with(0)
                page.insert_image(page.rect, stream=image.tobytes("png"))
                pdf.save(str(source / "scan.pdf"))
            database = output / "specs.sqlite3"
            database.write_bytes(b"existing database")

            report = run_pipeline(
                str(source),
                str(output),
                tesseract_path=str(root / "missing-tesseract.exe"),
            )

            self.assertFalse(report["database_updated"])
            self.assertIn("setup_ocr.ps1", report["errors"][0]["message"])
            self.assertEqual(database.read_bytes(), b"existing database")


if __name__ == "__main__":
    unittest.main()
