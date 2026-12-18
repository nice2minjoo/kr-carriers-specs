import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import fitz
from PySide6.QtCore import QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .pipeline import run_pipeline


APP_NAME = "통신사 규격 MCP DB 생성기"
OCR_LANGUAGE = "kor+eng"


def _settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "CarrierSpecsTool" / "settings.json"


def _resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[1]


def _discover_tesseract() -> str:
    bundled = _resource_root() / "tesseract" / "tesseract.exe"
    if bundled.is_file():
        return str(bundled)

    discovered = shutil.which("tesseract")
    if discovered:
        return discovered

    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        program_files = os.environ.get(variable)
        if program_files:
            installed = Path(program_files) / "Tesseract-OCR" / "tesseract.exe"
            if installed.is_file():
                return str(installed)
    return ""


def _load_settings() -> Dict[str, str]:
    path = _settings_path()
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(settings, dict):
            return settings
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        raise RuntimeError("이전 설정을 읽지 못했습니다: {}".format(exc))
    return {}


def _save_settings(settings: Dict[str, str]) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(str(temporary), str(path))


def _find_password_protected_pdf(source: Path) -> Optional[Path]:
    for path in sorted(source.rglob("*.pdf"), key=lambda item: str(item).lower()):
        try:
            with fitz.open(str(path)) as document:
                if document.needs_pass:
                    return path
        except Exception:
            continue
    return None


class PipelineWorker(QThread):
    progress = Signal(int, int, str)
    log_message = Signal(str)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        source: str,
        output: str,
        tesseract: str,
        pdf_password: str = "",
    ) -> None:
        super().__init__()
        self.source = source
        self.output = output
        self.tesseract = tesseract
        self.pdf_password = pdf_password

    def run(self) -> None:
        try:
            report = run_pipeline(
                self.source,
                self.output,
                self.tesseract,
                OCR_LANGUAGE,
                on_progress=self.progress.emit,
                on_log=self.log_message.emit,
                pdf_password=self.pdf_password,
            )
            self.completed.emit(report)
        except Exception as exc:
            self.failed.emit(str(exc))


class CarrierSpecsApp(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(960, 760)
        self.setMinimumSize(780, 700)
        self.worker = None
        self.started_at: Optional[float] = None
        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(1000)
        self.elapsed_timer.timeout.connect(self._update_elapsed)
        try:
            self.settings = _load_settings()
            self.settings_error = ""
        except RuntimeError as exc:
            self.settings = {}
            self.settings_error = str(exc)

        self.tesseract_path = (
            _discover_tesseract() or self.settings.get("tesseract_path", "")
        )
        self._build_ui()
        if self.settings_error:
            self._append_log(self.settings_error)
        self._update_ocr_status()

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("page")
        self.setCentralWidget(central)

        outer = QVBoxLayout(central)
        outer.setContentsMargins(26, 18, 26, 18)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(14)
        mark = QLabel("MCP")
        mark.setObjectName("brandMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(48, 48)
        header.addWidget(mark)

        heading = QVBoxLayout()
        heading.setSpacing(3)
        title = QLabel(APP_NAME)
        title.setObjectName("title")
        subtitle = QLabel("PDF·Word 규격서를 MCP 검색용 Markdown·SQLite DB로 만듭니다.")
        subtitle.setObjectName("subtitle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        header.addLayout(heading)
        header.addStretch(1)

        self.badge = QLabel("LOCAL  ·  kor + eng")
        self.badge.setObjectName("badge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(header)

        folders = self._make_card()
        folder_layout = QVBoxLayout(folders)
        folder_layout.setContentsMargins(20, 14, 20, 16)
        folder_layout.setSpacing(10)
        folder_layout.addWidget(self._section_title(
            "작업 폴더", "하위 폴더의 PDF·Word도 처리합니다. Word 변환에는 Microsoft Word가 필요합니다."
        ))

        self.source_edit = self._add_path_row(
            folder_layout,
            "문서 원본 폴더",
            self.settings.get("source_dir", ""),
            "원본 폴더 선택",
        )
        self.output_edit = self._add_path_row(
            folder_layout,
            "결과 저장 폴더",
            self.settings.get("output_dir", ""),
            "결과 폴더 선택",
        )
        outer.addWidget(folders)

        engine = self._make_card()
        engine_layout = QHBoxLayout(engine)
        engine_layout.setContentsMargins(18, 12, 18, 12)
        engine_layout.setSpacing(14)
        engine_icon = QLabel("OCR")
        engine_icon.setObjectName("engineIcon")
        engine_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        engine_icon.setFixedSize(44, 40)
        engine_layout.addWidget(engine_icon)

        engine_copy = QVBoxLayout()
        engine_copy.setSpacing(3)
        engine_title = QLabel("OCR 엔진")
        engine_title.setObjectName("fieldTitle")
        engine_description = QLabel("Tesseract  ·  한국어 + 영어  ·  tessdata_best")
        engine_description.setObjectName("subtitle")
        engine_copy.addWidget(engine_title)
        engine_copy.addWidget(engine_description)
        engine_layout.addLayout(engine_copy, 1)

        self.ocr_status = QLabel()
        self.ocr_status.setObjectName("statusPill")
        engine_layout.addWidget(self.ocr_status)
        outer.addWidget(engine)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.run_button = QPushButton("변환 및 DB 생성")
        self.run_button.setObjectName("primaryButton")
        self.run_button.setMinimumHeight(42)
        self.run_button.clicked.connect(self._start)
        actions.addWidget(self.run_button)

        self.open_output_button = QPushButton("결과 폴더 열기")
        self.open_output_button.setObjectName("secondaryButton")
        self.open_output_button.setMinimumHeight(42)
        self.open_output_button.setEnabled(False)
        self.open_output_button.clicked.connect(self._open_output)
        actions.addWidget(self.open_output_button)

        self.open_db_button = QPushButton("DB 위치 열기")
        self.open_db_button.setObjectName("secondaryButton")
        self.open_db_button.setMinimumHeight(42)
        self.open_db_button.setEnabled(False)
        self.open_db_button.clicked.connect(self._open_database)
        actions.addWidget(self.open_db_button)
        actions.addStretch(1)
        outer.addLayout(actions)

        status_row = QHBoxLayout()
        self.status_label = QLabel("대기 중")
        self.status_label.setObjectName("statusText")
        self.progress_label = QLabel("")
        self.progress_label.setObjectName("progressText")
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.progress_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.elapsed_label = QLabel("소요 시간: --:--:--")
        self.elapsed_label.setObjectName("progressText")
        status_row.addWidget(self.status_label)
        status_row.addWidget(self.progress_label, 1)
        status_row.addWidget(self.elapsed_label)
        outer.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("progressBar")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        outer.addWidget(self.progress_bar)

        log_card = self._make_card()
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(16, 12, 16, 14)
        log_layout.setSpacing(8)
        log_header = QHBoxLayout()
        log_header.addWidget(self._section_title("진행 내역", "처리 상태와 오류를 확인할 수 있습니다."))
        log_header.addStretch(1)
        clear_button = QPushButton("지우기")
        clear_button.setObjectName("textButton")
        clear_button.clicked.connect(self._clear_log)
        log_header.addWidget(clear_button)
        log_layout.addLayout(log_header)

        self.log = QTextEdit()
        self.log.setObjectName("log")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("작업을 시작하면 진행 상황과 결과가 여기에 표시됩니다.")
        self.log.setMinimumHeight(100)
        log_layout.addWidget(self.log)
        outer.addWidget(log_card, 1)

        self.setStyleSheet(self._style_sheet())

    def _add_path_row(
        self,
        parent: QVBoxLayout,
        label_text: str,
        initial_value: str,
        dialog_title: str,
    ) -> QLineEdit:
        row = QVBoxLayout()
        row.setSpacing(5)
        label = QLabel(label_text)
        label.setObjectName("fieldTitle")
        row.addWidget(label)

        controls = QHBoxLayout()
        controls.setSpacing(9)
        edit = QLineEdit(initial_value)
        edit.setObjectName("pathEdit")
        edit.setPlaceholderText("폴더 경로를 입력하거나 찾아보세요")
        edit.setMinimumHeight(38)
        controls.addWidget(edit, 1)

        browse = QPushButton("찾아보기")
        browse.setObjectName("secondaryButton")
        browse.setMinimumHeight(38)
        browse.clicked.connect(lambda: self._browse_folder(edit, dialog_title))
        controls.addWidget(browse)
        row.addLayout(controls)
        parent.addLayout(row)
        return edit

    @staticmethod
    def _make_card() -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        return card

    @staticmethod
    def _section_title(title_text: str, helper_text: str) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        title = QLabel(title_text)
        title.setObjectName("sectionTitle")
        helper = QLabel(helper_text)
        helper.setObjectName("subtitle")
        layout.addWidget(title)
        layout.addWidget(helper)
        return container

    def _browse_folder(self, edit: QLineEdit, title: str) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            title,
            edit.text().strip() or str(Path.home()),
        )
        if selected:
            edit.setText(selected)

    def _update_ocr_status(self) -> None:
        bundled_root = _resource_root() / "tesseract"
        bundled_models = bundled_root / "tessdata_best"
        if self.tesseract_path and Path(self.tesseract_path).is_file():
            if (bundled_root / "tesseract.exe").is_file() and all(
                (bundled_models / "{}.traineddata".format(lang)).is_file()
                for lang in ("kor", "eng")
            ):
                self.ocr_status.setText("포함됨 · 바로 사용 가능")
                self.ocr_status.setObjectName("statusPill")
            else:
                self.ocr_status.setText("시스템 OCR 감지됨")
                self.ocr_status.setObjectName("statusPill")
        else:
            self.ocr_status.setText("OCR 엔진을 찾을 수 없음")
            self.ocr_status.setObjectName("warningPill")
        self.ocr_status.style().unpolish(self.ocr_status)
        self.ocr_status.style().polish(self.ocr_status)

    def _start(self) -> None:
        source = self.source_edit.text().strip()
        output = self.output_edit.text().strip()
        if not source or not output:
            QMessageBox.warning(self, APP_NAME, "원본 폴더와 결과 폴더를 모두 선택하세요.")
            return
        if not Path(source).is_dir():
            QMessageBox.warning(self, APP_NAME, "문서 원본 폴더가 존재하지 않습니다.")
            return

        pdf_password = ""
        protected_pdf = _find_password_protected_pdf(Path(source))
        if protected_pdf is not None:
            pdf_password, accepted = QInputDialog.getText(
                self,
                APP_NAME,
                "암호화된 PDF 파일이 있습니다.\n{}\n\n문서 암호를 입력하세요:"
                .format(protected_pdf.name),
                QLineEdit.EchoMode.Password,
            )
            if not accepted:
                return
            if not pdf_password:
                QMessageBox.warning(self, APP_NAME, "문서 암호를 입력하세요.")
                return

        try:
            _save_settings({
                "source_dir": source,
                "output_dir": output,
                "tesseract_path": self.tesseract_path,
                "ocr_language": OCR_LANGUAGE,
            })
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME, "설정을 저장하지 못했습니다:\n{}".format(exc))
            return

        self.run_button.setEnabled(False)
        self.open_output_button.setEnabled(False)
        self.open_db_button.setEnabled(False)
        self.progress_bar.setValue(0)
        self.progress_label.clear()
        self.status_label.setText("처리 준비 중...")
        self._append_log("\n새 작업 시작")

        self.worker = PipelineWorker(
            source,
            output,
            self.tesseract_path,
            pdf_password,
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.log_message.connect(self._append_log)
        self.worker.completed.connect(self._show_report)
        self.worker.failed.connect(self._show_failure)
        self.worker.finished.connect(self.worker.deleteLater)
        self.started_at = time.monotonic()
        self._update_elapsed()
        self.elapsed_timer.start()
        self.worker.start()

    def _update_elapsed(self) -> None:
        if self.started_at is not None:
            seconds = int(time.monotonic() - self.started_at)
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            self.elapsed_label.setText(
                "소요 시간: {:02d}:{:02d}:{:02d}".format(hours, minutes, seconds)
            )

    def _finish_elapsed(self) -> str:
        self.elapsed_timer.stop()
        self._update_elapsed()
        self.started_at = None
        return self.elapsed_label.text()

    def _on_progress(self, current: int, total: int, name: str) -> None:
        self.progress_bar.setValue(round(current / total * 100) if total else 0)
        self.status_label.setText("문서 처리 중")
        self.progress_label.setText("{} / {}  ·  {}".format(current, total, name))

    def _show_report(self, report: Dict[str, Any]) -> None:
        elapsed = self._finish_elapsed()
        self.run_button.setEnabled(True)
        self.worker = None
        self.open_output_button.setEnabled(Path(report["output_dir"]).is_dir())
        self.open_db_button.setEnabled(Path(report["database_path"]).is_file())
        if report["database_updated"]:
            self.progress_bar.setValue(100)
            self.status_label.setText("완료 · DB가 갱신되었습니다.")
            ocr_pages = sum(
                1 for warning in report["review_warnings"]
                if warning["message"].startswith("OCR 적용")
            )
            summary = (
                "변환을 완료했습니다.\n\n"
                "처리 문서: {}개\n검색 청크: {}개\nOCR 페이지: {}개\n{}\n\nDB 위치:\n{}"
            ).format(
                report["processed_count"],
                report["chunk_count"],
                ocr_pages,
                elapsed,
                report["database_path"],
            )
            QMessageBox.information(self, APP_NAME, summary)
        else:
            if Path(report["database_path"]).is_file():
                self.status_label.setText("부분 완료 · 오류가 있어 기존 DB를 유지했습니다.")
                database_message = "기존 DB는 변경하지 않았습니다."
            else:
                self.status_label.setText("부분 완료 · 오류가 있어 DB를 생성하지 않았습니다.")
                database_message = "기존 DB가 없어 DB를 생성하지 않았습니다."
            summary = (
                "문서 처리: {}/{}개\n오류: {}건\n{}\n{}\n"
                "오류와 검수 항목을 진행 내역 및 reports 폴더에서 확인하세요."
            ).format(
                report["processed_count"],
                report["document_count"],
                len(report["errors"]),
                elapsed,
                database_message,
            )
            QMessageBox.warning(self, APP_NAME, summary)
        self._append_log(summary)
        if report["review_warnings"]:
            self._append_log("검수 권장 항목: {}건".format(len(report["review_warnings"])))

    def _show_failure(self, error: str) -> None:
        elapsed = self._finish_elapsed()
        self.run_button.setEnabled(True)
        self.worker = None
        self.status_label.setText("실패")
        self._append_log("작업 실패: {}\n{}".format(error, elapsed))
        QMessageBox.critical(
            self, APP_NAME, "작업을 완료하지 못했습니다:\n{}\n\n{}".format(error, elapsed)
        )

    def _append_log(self, message: str) -> None:
        self.log.append(message)
        self.log.ensureCursorVisible()

    def _clear_log(self) -> None:
        self.log.clear()

    def _open_output(self) -> None:
        path = self.output_edit.text().strip()
        if path and Path(path).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_database(self) -> None:
        output = Path(self.output_edit.text().strip())
        database = output / "specs.sqlite3"
        if database.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(database.parent)))

    def closeEvent(self, event: Any) -> None:
        if self.worker and self.worker.isRunning():
            answer = QMessageBox.question(
                self,
                APP_NAME,
                "변환 작업이 진행 중입니다. 종료하면 작업이 중단될 수 있습니다.\n종료할까요?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        event.accept()

    @staticmethod
    def _style_sheet() -> str:
        return """
            QWidget#page { background: #f3f6fb; color: #17243b; }
            QLabel#brandMark {
                background: #2357d8; color: white; border-radius: 14px;
                font-size: 15px; font-weight: 800;
            }
            QLabel#title { font-size: 23px; font-weight: 750; color: #182743; }
            QLabel#subtitle { font-size: 12px; color: #77849a; }
            QLabel#badge {
                background: #e8efff; color: #3159ae; border-radius: 12px;
                padding: 8px 12px; font-size: 11px; font-weight: 700;
            }
            QFrame#card {
                background: white; border: 1px solid #e6ebf2; border-radius: 14px;
            }
            QLabel#sectionTitle { font-size: 15px; font-weight: 700; color: #1d2b45; }
            QLabel#fieldTitle { font-size: 12px; font-weight: 650; color: #43516a; }
            QLineEdit#pathEdit {
                background: #fbfcfe; border: 1px solid #dce3ee; border-radius: 8px;
                padding: 0 12px; color: #2a3851; selection-background-color: #9db8ff;
            }
            QLineEdit#pathEdit:focus { border: 1px solid #5b82e5; background: white; }
            QPushButton {
                border: 0; border-radius: 8px; padding: 0 16px;
                font-size: 12px; font-weight: 650;
            }
            QPushButton#primaryButton { background: #2859d8; color: white; padding: 0 22px; }
            QPushButton#primaryButton:hover { background: #1f4ec4; }
            QPushButton#primaryButton:disabled { background: #a9badf; color: #eef2fa; }
            QPushButton#secondaryButton {
                background: #f0f3f8; color: #3c4b65; border: 1px solid #e1e7f0;
            }
            QPushButton#secondaryButton:hover { background: #e7edf7; }
            QPushButton#textButton { background: transparent; color: #718099; padding: 4px 8px; }
            QPushButton#textButton:hover { color: #2859d8; background: #f1f5ff; }
            QLabel#engineIcon {
                background: #edf4ff; color: #3564c5; border-radius: 10px;
                font-size: 12px; font-weight: 800;
            }
            QLabel#statusPill {
                background: #e9f7ef; color: #25804d; border-radius: 10px;
                padding: 7px 10px; font-size: 11px; font-weight: 700;
            }
            QLabel#warningPill {
                background: #fff3e7; color: #a85b12; border-radius: 10px;
                padding: 7px 10px; font-size: 11px; font-weight: 700;
            }
            QLabel#statusText { color: #35445e; font-size: 12px; font-weight: 650; }
            QLabel#progressText { color: #8591a5; font-size: 11px; }
            QProgressBar#progressBar {
                background: #e3e9f2; border: none; border-radius: 4px;
            }
            QProgressBar#progressBar::chunk { background: #3567e4; border-radius: 4px; }
            QTextEdit#log {
                background: #f8fafd; border: 1px solid #edf0f5; border-radius: 8px;
                padding: 10px; color: #48566e; font-family: Consolas, monospace;
                font-size: 11px;
            }
        """

def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Malgun Gothic", 10))
    window = CarrierSpecsApp()
    window.show()
    sys.exit(app.exec())
