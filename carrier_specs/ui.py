import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import fitz
from PySide6.QtCore import QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCursor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .pipeline import run_pipeline
from .admin import (
    count_documents,
    database_summary,
    detect_changes,
    latest_database,
    output_paths_for_document,
    search_documents,
)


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


class SearchWorker(QThread):
    completed = Signal(int, int, object)
    failed = Signal(int, str)

    def __init__(
        self,
        token: int,
        database: Path,
        query: str,
        carrier: str,
        search_content: bool,
        limit: int,
        offset: int,
    ) -> None:
        super().__init__()
        self.token = token
        self.database = database
        self.query = query
        self.carrier = carrier
        self.search_content = search_content
        self.limit = limit
        self.offset = offset

    def run(self) -> None:
        try:
            total = count_documents(
                self.database,
                self.query,
                self.carrier,
                search_content=self.search_content,
            )
            documents = search_documents(
                self.database,
                self.query,
                self.carrier,
                self.limit,
                self.offset,
                self.search_content,
            )
            self.completed.emit(self.token, total, documents)
        except Exception as exc:
            self.failed.emit(self.token, str(exc))


class ChangeWorker(QThread):
    completed = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, token: int, source: Path, database: Path) -> None:
        super().__init__()
        self.token = token
        self.source = source
        self.database = database

    def run(self) -> None:
        try:
            self.completed.emit(
                self.token, detect_changes(self.source, self.database)
            )
        except Exception as exc:
            self.failed.emit(self.token, str(exc))


class CarrierSpecsApp(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1180, 900)
        self.setMinimumSize(760, 620)
        self.worker = None
        self.search_page = 0
        self.search_page_size = 50
        self.search_token = 0
        self.search_workers = []
        self.change_token = 0
        self.change_workers = []
        self.search_total = 0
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
        self._refresh_admin(scan_changes=False)
        QTimer.singleShot(50, self._fit_initial_window)

    def _fit_initial_window(self) -> None:
        available = self.screen().availableGeometry()
        self.ensurePolished()
        self.centralWidget().layout().activate()
        generation = self.tabs.widget(0).widget()
        generation.layout().activate()
        content_height = max(
            generation.sizeHint().height(),
            generation.minimumSizeHint().height(),
        )
        chrome_height = self.height() - self.centralWidget().height()
        header_height = 0
        root_layout = self.centralWidget().layout()
        if root_layout and root_layout.count() > 0:
            first_item = root_layout.itemAt(0)
            if first_item and first_item.layout():
                header_height = first_item.layout().sizeHint().height()
        target_height = min(
            content_height
            + self.tabs.tabBar().height()
            + chrome_height
            + header_height
            + root_layout.contentsMargins().top()
            + root_layout.contentsMargins().bottom()
            + 48,
            available.height(),
        )
        target_width = min(max(self.width(), 1180), available.width())
        self.resize(target_width, max(self.minimumHeight(), target_height))
        QTimer.singleShot(25, self._clear_initial_scrollbar_if_possible)

    def _clear_initial_scrollbar_if_possible(self) -> None:
        self.log_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.log_card.updateGeometry()
        scroll = self.tabs.widget(0)
        if scroll.verticalScrollBar().maximum() <= 24:
            scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("page")
        self.setCentralWidget(central)

        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(20, 14, 20, 18)
        root_layout.setSpacing(8)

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

        root_layout.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("tabs")
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.tabs.tabBar().setExpanding(True)
        self.tabs.tabBar().setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        root_layout.addWidget(self.tabs, 1)

        generation_scroll = QScrollArea()
        generation_scroll.setWidgetResizable(True)
        generation_scroll.setFrameShape(QFrame.NoFrame)
        generation_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        generation_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        generation = QWidget()
        generation_scroll.setWidget(generation)
        outer = QVBoxLayout(generation)
        outer.setContentsMargins(10, 8, 10, 10)
        outer.setSpacing(6)
        self.tabs.addTab(generation_scroll, "생성 · 갱신")
        self._build_dashboard(outer)

        search = QWidget()
        search_layout = QVBoxLayout(search)
        search_layout.setContentsMargins(12, 12, 12, 16)
        search_layout.setSpacing(10)
        self._build_search(search_layout)
        self.tabs.addTab(search, "문서 검색")

        folders = self._make_card()
        folder_layout = QVBoxLayout(folders)
        folder_layout.setContentsMargins(14, 8, 14, 10)
        folder_layout.setSpacing(4)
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
        self.source_edit.textChanged.connect(self._update_open_buttons)
        self.output_edit.textChanged.connect(self._update_open_buttons)
        outer.addWidget(folders)

        engine = self._make_card()
        engine_layout = QHBoxLayout(engine)
        engine_layout.setContentsMargins(14, 8, 14, 8)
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

        actions_bar = QWidget()
        actions_bar.setObjectName("searchActions")
        actions = QHBoxLayout(actions_bar)
        actions.setContentsMargins(12, 8, 12, 8)
        actions.setSpacing(8)
        self.refresh_button = QPushButton("변경 확인(scan)")
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.setMinimumHeight(42)
        self.refresh_button.clicked.connect(lambda: self._refresh_admin())
        actions.addWidget(self.refresh_button)

        self.run_button = QPushButton("변환 및 DB 생성")
        self.run_button.setObjectName("primaryButton")
        self.run_button.setMinimumHeight(42)
        self.run_button.clicked.connect(self._start)
        actions.addWidget(self.run_button)

        self.open_output_button = QPushButton("결과 폴더 열기")
        self.open_output_button.setObjectName("secondaryButton")
        self.open_output_button.setMinimumHeight(42)
        self.open_output_button.setEnabled(Path(self.output_edit.text()).is_dir())
        self.open_output_button.clicked.connect(self._open_output)
        actions.addWidget(self.open_output_button)

        self.open_db_button = QPushButton("DB 위치 열기")
        self.open_db_button.setObjectName("secondaryButton")
        self.open_db_button.setMinimumHeight(42)
        self.open_db_button.setEnabled(
            latest_database(Path(self.output_edit.text())).is_file()
        )
        self.open_db_button.clicked.connect(self._open_database)
        actions.addWidget(self.open_db_button)
        actions.addStretch(1)
        outer.addWidget(actions_bar)

        self.progress_panel = QWidget()
        progress_layout = QVBoxLayout(self.progress_panel)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(5)
        status_row = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("statusText")
        self.progress_label = QLabel("")
        self.progress_label.setObjectName("progressText")
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.progress_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        status_row.addWidget(self.status_label)
        status_row.addWidget(self.progress_label, 1)
        progress_layout.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("progressBar")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        progress_layout.addWidget(self.progress_bar)
        self.progress_panel.hide()
        outer.addWidget(self.progress_panel)

        log_card = self._make_card()
        log_card.setObjectName("logCard")
        log_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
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
        self.log.setMinimumHeight(110)
        log_layout.addWidget(self.log)
        self.log_card = log_card
        outer.addWidget(log_card, 1)

        self.setStyleSheet(self._style_sheet())
        for button in self.findChildren(QPushButton):
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def _build_dashboard(self, layout: QVBoxLayout) -> None:
        toolbar = QHBoxLayout()
        toolbar.addWidget(self._section_title(
            "규격 DB 상태", "SQLite 현황과 원본 변경 사항을 확인합니다."
        ))
        layout.addLayout(toolbar)

        cards = QGridLayout()
        cards.setSpacing(10)
        self.document_stat, self.document_stat_detail = self._make_stat_card(
            cards, 0, 0, "문서", "0", detail=True
        )
        self.chunk_stat, self.chunk_stat_detail = self._make_stat_card(
            cards, 0, 1, "검색 청크", "0", detail=True
        )
        self.page_stat, self.page_stat_detail = self._make_stat_card(
            cards, 0, 2, "페이지", "0", detail=True
        )
        self.database_stat, self.database_stat_detail = self._make_stat_card(
            cards, 0, 3, "DB 크기", "0 B", detail=True
        )
        layout.addLayout(cards)

    def _build_search(self, layout: QVBoxLayout) -> None:
        search_card = self._make_card()
        search_card_layout = QVBoxLayout(search_card)
        search_card_layout.setContentsMargins(12, 10, 12, 10)
        search_card_layout.setSpacing(6)
        search_card_layout.addWidget(self._section_title(
            "문서 검색", "행을 더블클릭하면 Markdown 파일을 엽니다."
        ))
        header = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("pathEdit")
        self.search_edit.setPlaceholderText("문서 제목, 경로 또는 문서 본문 검색")
        self.search_edit.setMinimumHeight(40)
        self.search_edit.returnPressed.connect(self._search_documents)
        header.addWidget(self.search_edit, 1)
        self.carrier_filter = QComboBox()
        self.carrier_filter.addItems(["전체", "skt", "kt", "lgu", "standard", "common"])
        self.carrier_filter.currentTextChanged.connect(self._search_documents)
        header.addWidget(self.carrier_filter)
        self.search_content_check = QCheckBox("본문 포함")
        self.search_content_check.setChecked(True)
        self.search_content_check.toggled.connect(self._search_documents)
        header.addWidget(self.search_content_check)
        search_button = QPushButton("검색")
        search_button.setObjectName("primaryButton")
        search_button.setMinimumHeight(40)
        search_button.clicked.connect(self._search_documents)
        header.addWidget(search_button)
        search_card_layout.addLayout(header)
        layout.addWidget(search_card)

        self.document_table = self._make_table(
            ("문서", "통신사", "형식", "페이지", "OCR", "상태", "수정일", "검색 내용", "원본 경로"),
            (260, 70, 60, 65, 50, 65, 95, 260, 0),
        )
        self.document_table.cellDoubleClicked.connect(self._open_markdown_at_row)
        layout.addWidget(self.document_table, 1)

        actions_bar = QWidget()
        actions_bar.setObjectName("searchActions")
        actions = QHBoxLayout(actions_bar)
        actions.setContentsMargins(12, 8, 12, 8)
        actions.setSpacing(8)
        self.search_result_label = QLabel("검색어를 입력하거나 전체 문서를 조회하세요.")
        self.search_result_label.setObjectName("subtitle")
        actions.addWidget(self.search_result_label)
        actions.addStretch(1)
        self.search_previous_button = QPushButton("이전")
        self.search_previous_button.setObjectName("secondaryButton")
        self.search_previous_button.setMinimumHeight(36)
        self.search_previous_button.clicked.connect(lambda: self._change_search_page(-1))
        actions.addWidget(self.search_previous_button)
        self.search_page_label = QLabel("1 / 1")
        self.search_page_label.setObjectName("pagination")
        actions.addWidget(self.search_page_label)
        self.search_next_button = QPushButton("다음")
        self.search_next_button.setObjectName("secondaryButton")
        self.search_next_button.setMinimumHeight(36)
        self.search_next_button.clicked.connect(lambda: self._change_search_page(1))
        actions.addWidget(self.search_next_button)
        open_source = QPushButton("원본 폴더 열기")
        open_source.setObjectName("accentButton")
        open_source.setMinimumHeight(38)
        open_source.clicked.connect(lambda: self._open_selected_folder("source"))
        actions.addWidget(open_source)
        open_markdown = QPushButton("Markdown 폴더 열기")
        open_markdown.setObjectName("fileButton")
        open_markdown.setMinimumHeight(38)
        open_markdown.clicked.connect(lambda: self._open_selected_folder("markdown"))
        actions.addWidget(open_markdown)
        layout.addWidget(actions_bar)

    def _make_stat_card(
        self,
        grid: QGridLayout,
        row: int,
        column: int,
        title: str,
        value: str,
        detail: bool = False,
    ) -> Any:
        card = self._make_card()
        card.setMinimumHeight(82 if detail else 76)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        name = QLabel(title)
        name.setObjectName("subtitle")
        number = QLabel(value)
        number.setObjectName("statValue")
        card_layout.addWidget(name)
        card_layout.addWidget(number)
        detail_label = None
        if detail:
            detail_label = QLabel("")
            detail_label.setObjectName("statDetail")
            detail_label.setWordWrap(True)
            detail_label.setMinimumHeight(28)
            card_layout.addWidget(detail_label)
        grid.addWidget(card, row, column)
        return (number, detail_label) if detail else number

    @staticmethod
    def _make_table(headers: tuple, widths: tuple) -> QTableWidget:
        table = QTableWidget()
        table.setObjectName("dataTable")
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setDefaultSectionSize(30)
        for index, width in enumerate(widths):
            if width:
                table.horizontalHeader().setSectionResizeMode(
                    index, QHeaderView.ResizeMode.ResizeToContents
                )
        return table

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
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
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

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        size = float(size_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return "{:.0f} {}".format(size, unit) if unit == "B" else "{:.1f} {}".format(size, unit)
            size /= 1024
        return "{} B".format(size_bytes)

    def _refresh_admin(self, scan_changes: bool = True) -> None:
        output = Path(self.output_edit.text().strip()) if self.output_edit.text().strip() else None
        source = Path(self.source_edit.text().strip()) if self.source_edit.text().strip() else None
        database = latest_database(output) if output else Path()
        try:
            summary = database_summary(database, check_integrity=False)
            self.document_stat.setText(str(summary["document_count"]))
            self.chunk_stat.setText(str(summary["chunk_count"]))
            self.page_stat.setText(str(summary["page_count"]))
            self.database_stat.setText(self._format_size(summary["size_bytes"]))
            labels = {
                "skt": "SKT",
                "kt": "KT",
                "lgu": "LGU+",
                "standard": "표준",
                "common": "공통",
            }
            distribution = " · ".join(
                "{} {}".format(labels.get(name, name), count)
                for name, count in summary["carrier_counts"].items()
            )
            self.document_stat_detail.setText(distribution or "문서 없음")
            self.chunk_stat_detail.setText(
                "문서당 평균 {:.1f}개".format(summary["average_chunks"])
            )
            if summary["page_count"]:
                self.page_stat_detail.setText(
                    "OCR {} · {:.1f}%".format(
                        summary["ocr_page_count"],
                        summary["ocr_page_count"] / summary["page_count"] * 100,
                    )
                )
            else:
                self.page_stat_detail.setText("OCR 0 · 0.0%")
            database = latest_database(output) if output else Path()
            if summary["size_bytes"] and summary["document_count"]:
                average_kb = summary["size_bytes"] / summary["document_count"] / 1024
                self.database_stat_detail.setText(
                    "{} · 문서당 {:.0f} KB".format(database.name, average_kb)
                )
            else:
                self.database_stat_detail.setText("DB 없음")

            if scan_changes:
                if not database.is_file():
                    self._append_log("DB가 아직 생성되지 않았습니다.")
                elif not source or not source.is_dir():
                    self._append_log("원본 폴더를 선택하면 변경 사항을 확인할 수 있습니다.")
                else:
                    self._append_log("원본과 최신 DB의 파일 변경을 확인합니다...")
                    self.scan_started_at = time.monotonic()
                    self.change_token += 1
                    worker = ChangeWorker(
                        self.change_token, source, database
                    )
                    worker.completed.connect(self._show_changes)
                    worker.failed.connect(self._show_change_error)
                    worker.finished.connect(worker.deleteLater)
                    self.change_workers.append(worker)
                    worker.finished.connect(
                        lambda completed=worker: self._forget_change_worker(completed)
                    )
                    self.refresh_button.setEnabled(False)
                    worker.start()
            self._search_documents()
        except (OSError, sqlite3.Error, ValueError) as exc:
            QMessageBox.warning(self, APP_NAME, "DB 상태를 읽지 못했습니다:\n{}".format(exc))

    def _show_changes(self, token: int, changes: List[Dict[str, str]]) -> None:
        if token == self.change_token:
            self.refresh_button.setEnabled(True)
        elapsed = self._scan_elapsed()
        if changes:
            counts = {
                state: sum(change["state"] == state for change in changes)
                for state in ("추가", "변경", "삭제")
            }
            self._append_log(
                "변경 확인 완료: 추가 {}, 변경 {}, 삭제 {}".format(
                    counts["추가"], counts["변경"], counts["삭제"]
                )
            )
            for change in changes:
                self._append_log(
                    "  [{}] {}".format(change["state"], change["source_path"])
                )
        else:
            self._append_log("변경 확인 완료: 원본과 DB가 일치합니다.")
        self._append_log("소요 시간: {}".format(elapsed))

    def _show_change_error(self, token: int, error: str) -> None:
        if token == self.change_token:
            self.refresh_button.setEnabled(True)
            self._append_log("변경 확인 실패: {}".format(error))
            self._append_log("소요 시간: {}".format(self._scan_elapsed()))

    def _scan_elapsed(self) -> str:
        started_at = getattr(self, "scan_started_at", None)
        if started_at is None:
            return "00:00:00"
        seconds = int(time.monotonic() - started_at)
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return "{:02d}:{:02d}:{:02d}".format(hours, minutes, seconds)

    def _search_documents(self) -> None:
        self.search_page = 0
        self._load_search_page()

    def _load_search_page(self) -> None:
        output = self.output_edit.text().strip()
        if not output:
            self.document_table.setRowCount(0)
            self.search_total = 0
            self.search_result_label.setText("결과 저장 폴더를 선택하면 문서를 조회할 수 있습니다.")
            self.search_page_label.setText("1 / 1")
            self.search_previous_button.setEnabled(False)
            self.search_next_button.setEnabled(False)
            return
        database = latest_database(Path(output))
        self.search_token += 1
        token = self.search_token
        self.search_result_label.setText("검색 중...")
        self.search_previous_button.setEnabled(False)
        self.search_next_button.setEnabled(False)
        worker = SearchWorker(
            token,
            database,
            self.search_edit.text(),
            self.carrier_filter.currentText(),
            self.search_content_check.isChecked(),
            self.search_page_size,
            self.search_page * self.search_page_size,
        )
        worker.completed.connect(self._show_search_results)
        worker.failed.connect(self._show_search_error)
        worker.finished.connect(worker.deleteLater)
        self.search_workers.append(worker)
        worker.finished.connect(
            lambda completed=worker: self._forget_search_worker(completed)
        )
        worker.start()

    def _show_search_error(self, token: int, error: str) -> None:
        if token != self.search_token:
            return
        self.document_table.setRowCount(0)
        self.search_result_label.setText("검색 실패")
        QMessageBox.warning(self, APP_NAME, "문서 검색에 실패했습니다:\n{}".format(error))

    def _forget_search_worker(self, worker: SearchWorker) -> None:
        if worker in self.search_workers:
            self.search_workers.remove(worker)

    def _forget_change_worker(self, worker: ChangeWorker) -> None:
        if worker in self.change_workers:
            self.change_workers.remove(worker)

    def _show_search_results(
        self, token: int, total: int, documents: List[Dict[str, Any]]
    ) -> None:
        if token != self.search_token:
            return
        self.search_total = total
        page_count = max(1, (total + self.search_page_size - 1) // self.search_page_size)
        self.search_page = min(self.search_page, page_count - 1)
        self.document_table.setUpdatesEnabled(False)
        self.document_table.setRowCount(len(documents))
        for row_index, document in enumerate(documents):
            values = (
                document["title"],
                document["carrier"],
                Path(document["source_path"]).suffix.upper().lstrip("."),
                "p.{}".format(document["match_page"])
                if document["match_page"] is not None
                else document["page_count"] or 0,
                document["ocr_page_count"],
                document["status"],
                document["modified"],
                document["excerpt"] or "",
                document["source_path"],
            )
            for column, value in enumerate(values):
                self.document_table.setItem(
                    row_index, column, QTableWidgetItem(str(value))
                )
            self.document_table.item(row_index, 0).setData(
                Qt.ItemDataRole.UserRole, document["source_path"]
            )
        self.document_table.setUpdatesEnabled(True)
        start = self.search_page * self.search_page_size + 1 if documents else 0
        end = start + len(documents) - 1 if documents else 0
        page_count = max(1, (self.search_total + self.search_page_size - 1) // self.search_page_size)
        self.search_result_label.setText(
            "전체 {}개 · 현재 {}~{}".format(self.search_total, start, end)
        )
        self.search_page_label.setText("{} / {}".format(self.search_page + 1, page_count))
        self.search_previous_button.setEnabled(self.search_page > 0)
        self.search_next_button.setEnabled(self.search_page < page_count - 1)

    def _change_search_page(self, delta: int) -> None:
        self.search_page += delta
        self._load_search_page()

    def _selected_source_path(self) -> Optional[str]:
        row = self.document_table.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "먼저 문서를 선택하세요.")
            return None
        source_path = self.document_table.item(row, 0)
        if source_path is None:
            return None
        return source_path.data(Qt.ItemDataRole.UserRole) or ""

    def _open_markdown_at_row(self, row: int, _column: int) -> None:
        source_path_item = self.document_table.item(row, 0)
        if source_path_item is None:
            return
        source_path = source_path_item.data(Qt.ItemDataRole.UserRole)
        if not source_path:
            return
        output = Path(self.output_edit.text().strip())
        markdown, _ = output_paths_for_document(output, source_path)
        if not markdown.is_file():
            QMessageBox.warning(
                self, APP_NAME, "Markdown 파일을 찾을 수 없습니다:\n{}".format(markdown)
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(markdown)))

    def _open_selected_folder(self, kind: str) -> None:
        relative_path = self._selected_source_path()
        if relative_path is None:
            return
        if kind == "source":
            path = Path(self.source_edit.text().strip()) / Path(relative_path).parent
        else:
            output = Path(self.output_edit.text().strip())
            markdown, _ = output_paths_for_document(output, relative_path)
            path = markdown.parent
        if not path.is_dir():
            QMessageBox.warning(
                self, APP_NAME, "폴더를 찾을 수 없습니다:\n{}".format(path)
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_selected_document(self, kind: str) -> None:
        relative_path = self._selected_source_path()
        if relative_path is None:
            return
        if kind == "source":
            path = Path(self.source_edit.text().strip()) / relative_path
        else:
            output = Path(self.output_edit.text().strip())
            path, _ = output_paths_for_document(output, relative_path)
        if not path.is_file():
            QMessageBox.warning(self, APP_NAME, "파일을 찾을 수 없습니다:\n{}".format(path))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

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
        self.progress_panel.show()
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
            self.progress_label.setText(
                "{}  ·  {:02d}:{:02d}:{:02d}".format(
                    self.progress_label.text().split("  ·  ", 1)[0],
                    hours,
                    minutes,
                    seconds,
                )
            )

    def _finish_elapsed(self) -> str:
        self.elapsed_timer.stop()
        seconds = int(time.monotonic() - self.started_at) if self.started_at is not None else 0
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        self.started_at = None
        self.progress_label.clear()
        self.progress_panel.hide()
        return "소요 시간: {:02d}:{:02d}:{:02d}".format(hours, minutes, seconds)

    def _on_progress(self, current: int, total: int, name: str) -> None:
        self.progress_bar.setValue(round(current / total * 100) if total else 0)
        self.status_label.setText("문서 처리 중")
        self.progress_label.setText("{} / {}  ·  {}".format(current, total, name))

    def _show_report(self, report: Dict[str, Any]) -> None:
        elapsed = self._finish_elapsed()
        self.run_button.setEnabled(True)
        self.worker = None
        self._update_open_buttons()
        if report["database_updated"] and not report["errors"]:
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
        elif report["database_updated"]:
            self.progress_bar.setValue(100)
            self.status_label.setText("부분 완료 · 성공한 문서로 DB를 생성했습니다.")
            summary = (
                "문서 처리: {}/{}개\n오류: {}건\n검색 청크: {}개\n{}\n\n"
                "성공한 문서만 포함한 DB를 생성했습니다.\n"
                "실패한 문서는 새 DB에서 누락됐습니다. 오류 상세를 확인하세요.\n\nDB 위치:\n{}"
            ).format(
                report["processed_count"],
                report["document_count"],
                len(report["errors"]),
                report["chunk_count"],
                elapsed,
                report["database_path"],
            )
            QMessageBox.warning(self, APP_NAME, summary)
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
        if report["errors"]:
            self._append_log("오류 상세 ({}건):".format(len(report["errors"])))
            for index, error in enumerate(report["errors"], start=1):
                self._append_log(
                    "{}. [{}] {}".format(
                        index,
                        error.get("file", "알 수 없음"),
                        error.get("message", "오류 원인을 확인할 수 없습니다."),
                    )
                )
            self._append_log(
                "주의: 위 {}개 파일은 이 DB 스냅샷에 포함되지 않았습니다.".format(
                    len(report["errors"])
                )
            )
        if report["review_warnings"]:
            self._append_log("검수 권장 항목: {}건".format(len(report["review_warnings"])))
        self._refresh_admin(scan_changes=False)

    def _show_failure(self, error: str) -> None:
        elapsed = self._finish_elapsed()
        self.run_button.setEnabled(True)
        self.worker = None
        self._update_open_buttons()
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
        database = latest_database(output)
        if database.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(database.parent)))

    def _update_open_buttons(self) -> None:
        output_text = self.output_edit.text().strip()
        output = Path(output_text) if output_text else Path()
        self.open_output_button.setEnabled(bool(output_text) and output.is_dir())
        self.open_db_button.setEnabled(
            bool(output_text) and latest_database(output).is_file()
        )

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
        for worker in list(self.search_workers):
            if worker.isRunning():
                worker.wait(5000)
        for worker in list(self.change_workers):
            if worker.isRunning():
                worker.wait(5000)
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
            QPushButton#accentButton {
                background: #2859d8; color: white; border: 1px solid #214fc3;
                padding: 0 18px;
            }
            QPushButton#accentButton:hover { background: #1f4ec4; }
            QPushButton#fileButton {
                background: #16806a; color: white; border: 1px solid #126f5c;
                padding: 0 18px;
            }
            QPushButton#fileButton:hover { background: #116d5b; }
            QPushButton#secondaryButton {
                background: #f0f3f8; color: #3c4b65; border: 1px solid #e1e7f0;
            }
            QPushButton#secondaryButton:hover { background: #e7edf7; }
            QPushButton#secondaryButton:disabled {
                background: #f7f8fa; color: #b0b8c5; border-color: #e8ecf1;
            }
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
                background: #111827; border: 1px solid #0b1220; border-radius: 8px;
                padding: 11px; color: #d8e2f0; selection-background-color: #375a8f;
                font-family: Consolas, "Cascadia Mono", monospace;
                font-size: 11px;
            }
            QTabWidget#tabs::pane {
                background: white; border: 2px solid #dce4f0; border-radius: 10px;
                top: -1px;
            }
            QWidget#searchActions {
                background: white; border: 1px solid #e2e8f1; border-radius: 10px;
            }
            QScrollArea { background: transparent; border: 0; }
            QTabBar::tab {
                background: #eef2f7; color: #52617a; border: 2px solid #dce4f0;
                border-bottom-color: #dce4f0; border-top-left-radius: 9px;
                border-top-right-radius: 9px; min-height: 42px; padding: 0 22px;
                margin-right: 4px; font-weight: 700;
            }
            QTabBar::tab:selected {
                background: #2859d8; color: white; border-color: #2859d8;
            }
            QTabBar::tab:hover:!selected { background: #e2e9f4; color: #294a88; }
            QLabel#statValue {
                color: #1d4fc8; font-size: 22px; font-weight: 800;
            }
            QLabel#statDetail {
                color: #52647f; font-size: 11px; font-weight: 600;
            }
            QLabel#pagination {
                min-width: 48px; color: #40516e; font-weight: 700;
                qproperty-alignment: AlignCenter;
            }
            QTableWidget#dataTable {
                background: white; border: 1px solid #e2e8f1; border-radius: 8px;
                gridline-color: #e7ecf4; selection-background-color: #e4edff;
                selection-color: #17243b;
            }
            QTableWidget#dataTable::item { padding: 5px; }
            QTableWidget#dataTable QScrollBar:vertical { width: 12px; }
            QHeaderView::section {
                background: #f6f8fb; color: #52617a; border: 0;
                border-bottom: 1px solid #dde5ef; padding: 8px; font-weight: 700;
            }
            QComboBox {
                background: white; border: 1px solid #dce3ee; border-radius: 8px;
                padding: 0 12px; min-height: 38px; min-width: 90px;
            }
        """

def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Malgun Gothic", 10))
    window = CarrierSpecsApp()
    window.show()
    sys.exit(app.exec())
