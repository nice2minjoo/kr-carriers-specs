import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from carrier_specs.ui import APP_NAME, CarrierSpecsApp, _find_password_protected_pdf


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_main_window_initializes_with_bundled_ocr_status_and_paths(self):
        window = CarrierSpecsApp()
        try:
            self.assertEqual(window.windowTitle(), APP_NAME)
            self.assertIsNotNone(window.source_edit)
            self.assertIsNotNone(window.output_edit)
            self.assertIsNotNone(window.progress_bar)
            self.assertIsNotNone(window.log)
            self.assertIn(window.ocr_status.text(), (
                "포함됨 · 바로 사용 가능",
                "시스템 OCR 감지됨",
                "OCR 엔진을 찾을 수 없음",
            ))
        finally:
            window.close()

    def test_password_protected_pdf_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            protected = os.path.join(directory, "protected.pdf")
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text((72, 72), "Protected document")
                pdf.save(
                    protected,
                    encryption=fitz.PDF_ENCRYPT_AES_256,
                    owner_pw="secret",
                    user_pw="secret",
                )

            found = _find_password_protected_pdf(Path(directory))

        self.assertEqual(found.name, "protected.pdf")

    def test_start_prompts_for_pdf_password_and_passes_it_to_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            protected = os.path.join(directory, "protected.pdf")
            with fitz.open() as pdf:
                pdf.new_page()
                pdf.save(
                    protected,
                    encryption=fitz.PDF_ENCRYPT_AES_256,
                    owner_pw="secret",
                    user_pw="secret",
                )

            window = CarrierSpecsApp()
            window.source_edit.setText(directory)
            window.output_edit.setText(directory)
            try:
                with mock.patch("carrier_specs.ui._save_settings"), \
                     mock.patch("carrier_specs.ui.PipelineWorker.start"), \
                     mock.patch(
                         "carrier_specs.ui.QInputDialog.getText",
                         return_value=("secret", True),
                     ) as get_text:
                    window._start()

                    self.assertTrue(get_text.called)
                    self.assertEqual(window.worker.pdf_password, "secret")
            finally:
                window.close()

    def test_default_window_height_fits_the_full_layout(self):
        window = CarrierSpecsApp()
        try:
            window.resize(960, 760)
            window.show()
            self.application.processEvents()
            layout = window.centralWidget().layout()
            self.assertLessEqual(
                layout.minimumSize().height(),
                window.centralWidget().height(),
            )
        finally:
            window.close()

    def test_elapsed_time_updates_and_stops_for_each_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            window = CarrierSpecsApp()
            window.source_edit.setText(directory)
            window.output_edit.setText(directory)
            report = {
                "output_dir": directory,
                "database_path": os.path.join(directory, "specs.sqlite3"),
                "database_updated": True,
                "processed_count": 1,
                "chunk_count": 1,
                "review_warnings": [],
                "document_count": 1,
                "pdf_count": 1,
                "errors": [],
            }
            try:
                with mock.patch("carrier_specs.ui._save_settings"), \
                     mock.patch("carrier_specs.ui.PipelineWorker.start"), \
                     mock.patch("carrier_specs.ui.time.monotonic") as clock, \
                     mock.patch("carrier_specs.ui.QMessageBox.information") as information, \
                     mock.patch("carrier_specs.ui.QMessageBox.warning") as warning, \
                     mock.patch("carrier_specs.ui.QMessageBox.critical") as critical:
                    clock.return_value = 10
                    window._start()
                    self.assertTrue(window.elapsed_timer.isActive())
                    self.assertEqual(window.elapsed_label.text(), "소요 시간: 00:00:00")
                    clock.return_value = 3671
                    window._update_elapsed()
                    self.assertEqual(window.elapsed_label.text(), "소요 시간: 01:01:01")
                    window._show_report(report)
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("소요 시간: 01:01:01", information.call_args.args[2])
                    self.assertIn("소요 시간: 01:01:01", window.log.toPlainText())

                    clock.return_value = 4000
                    window._start()
                    self.assertEqual(window.elapsed_label.text(), "소요 시간: 00:00:00")
                    clock.return_value = 4007
                    window._show_report(dict(report, database_updated=False, errors=[{}]))
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("소요 시간: 00:00:07", warning.call_args.args[2])
                    self.assertIn("기존 DB가 없어 DB를 생성하지 않았습니다.", warning.call_args.args[2])

                    clock.return_value = 5000
                    window._start()
                    clock.return_value = 5003
                    window._show_failure("오류")
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertEqual(window.elapsed_label.text(), "소요 시간: 00:00:03")
                    self.assertIn("소요 시간: 00:00:03", critical.call_args.args[2])
            finally:
                window.close()
