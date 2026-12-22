import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton, QTableWidgetItem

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
            self.assertFalse(window.progress_panel.isVisible())
            self.assertEqual(window.log.parentWidget(), window.log_card)
            self.assertNotEqual(
                window.open_output_button.parentWidget().parentWidget().sizePolicy().verticalPolicy().name,
                "Expanding",
            )
            self.assertEqual(window.tabs.count(), 2)
            self.assertIsNotNone(window.document_table)
            self.assertTrue(window.search_previous_button.isEnabled() is False)
            self.assertRegex(window.search_page_label.text(), r"^1 / \d+$")
            self.assertEqual(window.tabs.tabText(0), "생성 · 갱신")
            self.assertEqual(window.tabs.tabText(1), "문서 검색")
            self.assertEqual(
                window.tabs.tabBar().cursor().shape().name,
                "PointingHandCursor",
            )
            self.assertEqual(window.search_page_size, 50)
            self.assertEqual(window.refresh_button.text(), "변경 확인(scan)")
            self.assertEqual(window.refresh_button.objectName(), "secondaryButton")
            self.assertEqual(
                window.tabs.widget(0).horizontalScrollBarPolicy(),
                __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
            )
            self.assertNotIn(
                "accentButton",
                [button.objectName() for button in window.tabs.widget(0).findChildren(QPushButton)],
            )
            self.assertTrue(all(
                button.cursor().shape() == __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.CursorShape.PointingHandCursor
                for button in window.findChildren(QPushButton)
            ))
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
            window.resize(760, 620)
            window.show()
            self.application.processEvents()
            layout = window.centralWidget().layout()
            self.assertLessEqual(
                layout.minimumSize().height(),
                window.centralWidget().height(),
            )
        finally:
            window.close()

    def test_initial_window_fit_hides_unneeded_vertical_scrollbar(self):
        window = CarrierSpecsApp()
        try:
            window.show()
            self.application.processEvents()
            window._fit_initial_window()
            self.application.processEvents()
            window._clear_initial_scrollbar_if_possible()
            self.application.processEvents()
            scroll = window.tabs.widget(0)
            self.assertTrue(
                scroll.verticalScrollBarPolicy()
                == __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                or scroll.verticalScrollBar().maximum() == 0
                or window.screen().availableGeometry().height() <= 800
            )
        finally:
            window.close()

    def test_existing_paths_enable_open_buttons_and_search_actions_open_expected_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = os.fspath(directory)
            output = os.path.join(root, "output")
            source_folder = os.path.join(root, "source", "KT")
            markdown_folder = os.path.join(output, "markdown", "KT")
            os.makedirs(source_folder)
            os.makedirs(markdown_folder)
            database = os.path.join(output, "specs.sqlite3")
            with open(database, "wb") as stream:
                stream.write(b"database placeholder")
            markdown = os.path.join(markdown_folder, "spec-123456789abc.md")
            with open(markdown, "w", encoding="utf-8") as stream:
                stream.write("# spec")

            window = CarrierSpecsApp()
            try:
                window.source_edit.setText(os.path.join(root, "source"))
                window.output_edit.setText(output)
                self.assertTrue(window.open_output_button.isEnabled())
                self.assertTrue(window.open_db_button.isEnabled())

                window.document_table.setRowCount(1)
                source_item = QTableWidgetItem("KT/spec.pdf")
                source_item.setData(
                    __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.ItemDataRole.UserRole,
                    "KT/spec.pdf",
                )
                window.document_table.setItem(0, 0, source_item)
                window.document_table.selectRow(0)
                with mock.patch("carrier_specs.ui.QDesktopServices.openUrl") as open_url:
                    window._open_markdown_at_row(0, 0)
                    opened_markdown = open_url.call_args.args[0].toLocalFile()
                    self.assertEqual(os.path.basename(opened_markdown), "spec-123456789abc.md")
                    self.assertEqual(os.path.basename(os.path.dirname(opened_markdown)), "KT")
                    open_url.reset_mock()
                    window._open_selected_folder("source")
                    self.assertTrue(os.path.samefile(
                        open_url.call_args.args[0].toLocalFile(), source_folder
                    ))
                    open_url.reset_mock()
                    window._open_selected_folder("markdown")
                    self.assertTrue(os.path.samefile(
                        open_url.call_args.args[0].toLocalFile(), markdown_folder
                    ))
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
                    self.assertIn("00:00:00", window.progress_label.text())
                    clock.return_value = 3671
                    window._update_elapsed()
                    self.assertIn("01:01:01", window.progress_label.text())
                    window._show_report(report)
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("소요 시간: 01:01:01", information.call_args.args[2])
                    self.assertIn("소요 시간: 01:01:01", window.log.toPlainText())

                    clock.return_value = 4000
                    window._start()
                    self.assertIn("00:00:00", window.progress_label.text())
                    clock.return_value = 4007
                    window._show_report(dict(report, database_updated=False, errors=[{}]))
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("소요 시간: 00:00:07", warning.call_args.args[2])
                    self.assertIn("기존 DB가 없어 DB를 생성하지 않았습니다.", warning.call_args.args[2])
                    self.assertIn("오류 상세 (1건)", window.log.toPlainText())

                    clock.return_value = 6000
                    window._start()
                    clock.return_value = 6004
                    window._show_report(dict(
                        report,
                        database_updated=True,
                        processed_count=1,
                        document_count=2,
                        errors=[{"file": "broken.pdf"}],
                    ))
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("성공한 문서만 포함한 DB를 생성했습니다.", warning.call_args.args[2])
                    self.assertIn("부분 완료", window.status_label.text())

                    clock.return_value = 5000
                    window._start()
                    clock.return_value = 5003
                    window._show_failure("오류")
                    self.assertFalse(window.elapsed_timer.isActive())
                    self.assertIn("00:00:03", window.log.toPlainText())
                    self.assertIn("소요 시간: 00:00:03", critical.call_args.args[2])
            finally:
                window.close()
