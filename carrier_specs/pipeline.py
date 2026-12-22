import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import fitz

from .admin import latest_database, new_database_path

CACHE_VERSION = 4
MIN_NATIVE_TEXT_LENGTH = 40
MIN_IMAGE_COVERAGE_FOR_OCR = 0.2
OCR_LONGEST_SIDE_PIXELS = 2200
CHUNK_SIZE = 2400
CHUNK_OVERLAP = 250

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]


class DocumentProcessingError(Exception):
    pass


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _image_coverage(page: Any) -> float:
    page_area = page.rect.get_area()
    if page_area <= 0:
        return 0.0
    image_rectangles = set()
    for image in page.get_image_info():
        rectangle = fitz.Rect(image["bbox"]) & page.rect
        if not rectangle.is_empty:
            image_rectangles.add(tuple(round(value, 2) for value in rectangle))
    image_area = sum(
        (rectangle[2] - rectangle[0]) * (rectangle[3] - rectangle[1])
        for rectangle in image_rectangles
    )
    return min(image_area / page_area, 1.0)


def _ocr_page(page: Any, tesseract_path: str, language: str, full: bool) -> str:
    executable = Path(tesseract_path) if tesseract_path else None
    if executable is None:
        discovered = shutil.which("tesseract")
        if discovered:
            executable = Path(discovered)
        else:
            program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
            default_executable = Path(program_files) / "Tesseract-OCR" / "tesseract.exe"
            if default_executable.is_file():
                executable = default_executable
    if executable is None or not executable.is_file():
        raise DocumentProcessingError(
            "스캔 페이지가 있지만 Tesseract를 찾을 수 없습니다. "
            "setup_ocr.ps1을 실행하거나 UI에서 실행 파일 경로를 지정하세요."
        )

    executable_dir = str(executable.parent)
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    if executable_dir.lower() not in (entry.lower() for entry in path_entries):
        os.environ["PATH"] = executable_dir + os.pathsep + os.environ.get("PATH", "")

    tessdata_prefix = None
    bundled_tessdata = executable.parent / "tessdata_best"
    if bundled_tessdata.is_dir():
        tessdata_prefix = str(bundled_tessdata)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not tessdata_prefix and local_app_data:
        best_tessdata = Path(local_app_data) / "Tesseract-OCR" / "tessdata_best"
        if best_tessdata.is_dir():
            tessdata_prefix = str(best_tessdata)
    if not tessdata_prefix:
        tessdata_prefix = os.environ.get("TESSDATA_PREFIX")
    if not tessdata_prefix and local_app_data:
        user_tessdata = Path(local_app_data) / "Tesseract-OCR" / "tessdata"
        if user_tessdata.is_dir():
            tessdata_prefix = str(user_tessdata)

    max_dimension = max(page.rect.width, page.rect.height)
    dpi = max(72, round(OCR_LONGEST_SIDE_PIXELS * 72 / max_dimension))
    try:
        if full:
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(dpi / 72, dpi / 72),
                alpha=False,
            )
            command = [
                str(executable),
                "stdin",
                "stdout",
                "-l",
                language,
                "--psm",
                "3",
            ]
            if tessdata_prefix:
                command.extend(["--tessdata-dir", tessdata_prefix])
            completed = subprocess.run(
                command,
                input=pixmap.tobytes("png"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode != 0:
                message = completed.stderr.decode("utf-8", errors="replace").strip()
                raise DocumentProcessingError(
                    "Tesseract OCR 실패: {}".format(message or completed.returncode)
                )
            return completed.stdout.decode("utf-8", errors="replace").strip()

        text_page = page.get_textpage_ocr(
            language=language,
            dpi=dpi,
            full=False,
            tessdata=tessdata_prefix,
        )
        return page.get_text("text", textpage=text_page).strip()
    except DocumentProcessingError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise DocumentProcessingError("OCR가 180초 안에 완료되지 않았습니다.") from exc
    except Exception as exc:
        raise DocumentProcessingError(
            "OCR 실행 실패(Tesseract 및 '{}' 언어 데이터 확인 필요): {}".format(language, exc)
        ) from exc


def _extract_pdf(
    path: Path,
    tesseract_path: str,
    ocr_language: str,
    password: str = "",
) -> Dict[str, Any]:
    pages = []
    try:
        document = fitz.open(str(path))
    except Exception as exc:
        raise DocumentProcessingError("PDF를 열 수 없습니다: {}".format(exc)) from exc

    with document:
        if document.needs_pass:
            if not password:
                raise DocumentProcessingError("암호화된 PDF 문서의 암호가 필요합니다.")
            if document.authenticate(password) <= 0:
                raise DocumentProcessingError("PDF 문서 암호가 올바르지 않습니다.")
        if document.page_count == 0:
            raise DocumentProcessingError("페이지가 없는 PDF입니다.")

        for page_number, page in enumerate(document, start=1):
            warnings = []
            text = page.get_text("text").strip()
            if not text and not page.get_image_info() and not page.get_drawings() and not page.first_annot:
                scale = min(1.0, OCR_LONGEST_SIDE_PIXELS / max(page.rect.width, page.rect.height))
                pixmap = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False
                )
                samples = pixmap.samples
                if samples.count(255) == len(samples):
                    pages.append({
                        "page": page_number,
                        "text": "",
                        "normalized_text": "",
                        "used_ocr": False,
                        "warnings": ["빈 페이지로 확인되어 텍스트 없이 보존했습니다."],
                    })
                    continue
            native_text_length = len(re.sub(r"\s+", "", text))
            full_ocr = not text
            used_ocr = full_ocr or (
                native_text_length < MIN_NATIVE_TEXT_LENGTH
                and _image_coverage(page) >= MIN_IMAGE_COVERAGE_FOR_OCR
            )
            if used_ocr:
                text = _ocr_page(page, tesseract_path, ocr_language, full=full_ocr)
                if not text:
                    raise DocumentProcessingError(
                        "{}페이지에서 텍스트를 추출하지 못했습니다.".format(page_number)
                    )
                warnings.append(
                    "OCR 적용(이미지 보완) - 주요 수치와 표를 원문과 대조하세요."
                    if not full_ocr
                    else "OCR 적용 - 주요 수치와 표를 원문과 대조하세요."
                )

            if not text:
                raise DocumentProcessingError(
                    "{}페이지의 추출 결과가 비어 있습니다.".format(page_number)
                )
            pages.append({
                "page": page_number,
                "text": text,
                "normalized_text": _normalize_text(text),
                "used_ocr": used_ocr,
                "warnings": warnings,
            })

    return {"cache_version": CACHE_VERSION, "pages": pages}


def _extract_document(
    path: Path,
    tesseract_path: str,
    ocr_language: str,
    pdf_password: str = "",
) -> Dict[str, Any]:
    if path.suffix.lower() == ".pdf":
        return _extract_pdf(path, tesseract_path, ocr_language, pdf_password)

    powershell = shutil.which("powershell.exe")
    if not powershell:
        raise DocumentProcessingError("Word 변환에 필요한 Windows PowerShell을 찾을 수 없습니다.")
    script = Path(__file__).resolve().parent / "word_to_pdf.ps1"
    if not script.is_file():
        raise DocumentProcessingError("Word 변환 스크립트를 찾을 수 없습니다: {}".format(script))
    try:
        with tempfile.TemporaryDirectory(prefix="carrier-specs-word-") as directory:
            pdf_path = Path(directory) / "document.pdf"
            completed = subprocess.run(
                [
                    powershell, "-NoProfile", "-NonInteractive", "-File", str(script),
                    "-SourcePath", str(path), "-PdfPath", str(pdf_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=300,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode != 0:
                message = completed.stderr.decode("utf-8", errors="replace").strip()
                raise DocumentProcessingError(
                    "Word PDF 변환 실패 (Microsoft Word 설치 및 문서 권한 확인): {}".format(
                        message or completed.returncode
                    )
                )
            if not pdf_path.is_file():
                raise DocumentProcessingError("Word가 임시 PDF를 생성하지 않았습니다.")
            extracted = _extract_pdf(pdf_path, tesseract_path, ocr_language)
            extracted["pages"][0]["warnings"].append(
                "Word를 PDF로 렌더링한 페이지 번호입니다. 원본 Word와 대조하세요."
            )
            return extracted
    except subprocess.TimeoutExpired as exc:
        raise DocumentProcessingError(
            "Word PDF 변환이 300초 안에 완료되지 않았습니다. "
            "Word의 경고 창이나 남은 Word 프로세스를 확인하세요."
        ) from exc


def _is_structural_line(line: str) -> bool:
    return bool(re.fullmatch(r"\d{1,3}[.)]?", line) or re.match(
        r"^(?:#{1,6}\s|[-*•▪◦○●■□▶◆◇]\s+|\(?\d{1,3}(?:\.\d+)*[.)]?\s+|"
        r"[①-⑳]\s*|[가-힣]\)\s*)",
        line,
    ))


def _is_heading_line(line: str) -> bool:
    return bool(re.match(r"^\d{1,3}(?:\.\d+)*\.?\s+\S", line))


def _has_layout_markers(line: str) -> bool:
    return bool("\t" in line or "|" in line or re.search(r"\.{3,}|…{2,}", line))


def _looks_like_continuation(previous: str, current: str) -> bool:
    if previous.endswith("-") and re.match(r"^[a-z]", current):
        return True
    if re.search(
        r"(?:은|는|이|가|을|를|의|에|에서|으로|로|와|과|및|또는|부터|까지|"
        r"보다|에게|한테|하고|하며|하여|해서|후|전|중|위해|통해)$",
        previous,
    ):
        return True
    if re.match(r"^(?:에서|부터|까지|으로|로|은|는|이|가|을|를|에|와|과)\s+", current):
        return True
    return bool(
        re.search(r"\b(?:and|or|of|in|on|to|for|with|by|from|that|which)$", previous, re.I)
        and re.match(r"^[a-z]", current)
    )


def _normalize_text(text: str) -> str:
    lines = [
        re.sub(r"[^\S\r\n\t]+", " ", line.replace("\u00a0", " ")).strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    normalized = []
    for line in lines:
        if not line:
            if normalized and normalized[-1]:
                normalized.append("")
            continue

        if normalized and normalized[-1]:
            previous = normalized[-1]
            may_join = (
                len(previous) >= 2
                and not _is_structural_line(line)
                and not _is_heading_line(previous)
                and not _has_layout_markers(previous)
                and not _has_layout_markers(line)
                and not re.search(r"[.!?。？！；;：:]$", previous)
                and _looks_like_continuation(previous, line)
            )
            if may_join:
                if previous.endswith("-") and re.match(r"^[a-z]", line):
                    normalized[-1] = previous[:-1] + line
                else:
                    normalized[-1] = previous + " " + line
                continue
        normalized.append(line)

    return "\n".join(normalized).strip()


def _split_text(text: str, chunk_size: int = CHUNK_SIZE,
                overlap: int = CHUNK_OVERLAP) -> List[str]:
    text = text.strip()
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + chunk_size // 2, end)
            if boundary > start:
                end = boundary
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(str(temporary), str(path))


def _carrier_for_path(source_path: str) -> str:
    parts = [
        re.sub(r"[^A-Za-z0-9가-힣]+", "", part).lower()
        for part in Path(source_path).parts
    ]
    if any("standard" in part for part in parts):
        return "standard"
    if any(part in ("sk", "skt", "sktelecom") for part in parts):
        return "skt"
    if "kt" in parts:
        return "kt"
    if any(part in ("lgu", "lguplus") for part in parts):
        return "lgu"
    if any("3사" in part or "공통" in part or "common" in part for part in parts):
        return "common"
    return "common"


def _build_markdown(
    title: str,
    source_path: str,
    modified: str,
    carrier: str,
    pages: List[Dict[str, Any]],
) -> str:
    status = "ocr" if any(page["used_ocr"] for page in pages) else "native"
    parts = [
        "---",
        "title: {}".format(json.dumps(title, ensure_ascii=False)),
        "carrier: {}".format(carrier),
        "source_file: {}".format(json.dumps(Path(source_path).name, ensure_ascii=False)),
        "source_path: {}".format(json.dumps(source_path, ensure_ascii=False)),
        "modified: {}".format(modified),
        "pages: {}".format(len(pages) if all(page["page"] is not None for page in pages) else "null"),
        "status: {}".format(status),
        "---",
        "",
    ]
    for page in pages:
        parts.extend([
            "## p.{}".format(page["page"]) if page["page"] is not None else "## 문서 본문 (페이지 번호 없음)",
            "",
        ])
        for warning in page.get("warnings", []):
            parts.extend(["> 검수 권장: {}".format(warning), ""])
        parts.extend([
            "### 정리본",
            "",
            page.get("normalized_text", page["text"]),
            "",
            "### 원문 추출",
            "",
            page["text"],
            "",
        ])
    return "\n".join(parts)


def _database_chunks(document: Dict[str, Any]) -> List[Tuple[Optional[int], str]]:
    chunks = []
    for page in document["pages"]:
        content_text = page.get("normalized_text", page["text"])
        if content_text.strip():
            chunks.append((page["page"], content_text))
    return chunks


def _build_database(target: Path, documents: List[Dict[str, Any]]) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=target.stem + "-", suffix=".tmp", dir=str(target.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    connection = None
    try:
        connection = sqlite3.connect(str(temporary))
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            """
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                carrier TEXT NOT NULL,
                source_path TEXT,
                modified TEXT NOT NULL,
                status TEXT NOT NULL,
                pages INTEGER,
                size_bytes INTEGER,
                chars INTEGER,
                duplicate_group TEXT,
                keep INTEGER,
                sha256 TEXT NOT NULL,
                ocr_page_count INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY,
                document_id INTEGER NOT NULL REFERENCES documents(id),
                page_number INTEGER,
                text TEXT NOT NULL
            );
            CREATE INDEX documents_carrier_title ON documents(carrier, title);
            CREATE INDEX chunks_document_page ON chunks(document_id, page_number);
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                text,
                content='chunks',
                content_rowid='id',
                tokenize='trigram'
            );
            """
        )

        now = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
        chunk_count = 0
        for document in documents:
            cursor = connection.execute(
                """
                INSERT INTO documents (
                    path, title, carrier, source_path, modified, status, pages,
                    size_bytes, chars, duplicate_group, keep, sha256,
                    ocr_page_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document.get(
                        "path",
                        Path(document["source_path"]).with_suffix(".md").as_posix(),
                    ),
                    document["title"],
                    {"skt": "SKT", "kt": "KT", "lgu": "LGU+"}.get(
                        document["carrier"], document["carrier"]
                    ),
                    document["source_path"],
                    document["modified"],
                    document["status"],
                    len(document["pages"]) if all(page["page"] is not None for page in document["pages"]) else None,
                    document.get("size_bytes"),
                    sum(len(page["text"]) for page in document["pages"]),
                    None,
                    None,
                    document["sha256"],
                    sum(1 for page in document["pages"] if page["used_ocr"]),
                    now,
                ),
            )
            document_id = cursor.lastrowid
            chunks = _database_chunks(document)
            connection.executemany(
                """
                INSERT INTO chunks (document_id, page_number, text)
                VALUES (?, ?, ?)
                """,
                [(document_id, page_number, text) for page_number, text in chunks],
            )
            chunk_count += len(chunks)

        connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError("생성한 DB 무결성 검사 실패: {}".format(integrity))
        connection.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'specs' LIMIT 1"
        ).fetchall()
        connection.close()
        connection = None
        os.replace(str(temporary), str(target))
        return chunk_count
    finally:
        if connection is not None:
            connection.close()
        if temporary.exists():
            temporary.unlink()


def run_pipeline(
    source_dir: str,
    output_dir: str,
    tesseract_path: str = "",
    ocr_language: str = "kor+eng",
    on_progress: Optional[ProgressCallback] = None,
    on_log: Optional[LogCallback] = None,
    pdf_password: str = "",
) -> Dict[str, Any]:
    source = Path(source_dir).expanduser().resolve()
    output = Path(output_dir).expanduser().resolve()
    if not source.is_dir():
        raise ValueError("원본 폴더가 존재하지 않습니다.")
    if not ocr_language.strip():
        raise ValueError("OCR 언어를 입력하세요. 기본값은 kor+eng입니다.")

    source_files = sorted(
        (path for path in source.rglob("*") if path.is_file()
         and path.suffix.lower() in (".pdf", ".doc", ".docx")
         and not (path.suffix.lower() in (".doc", ".docx") and path.name.startswith("~$"))),
        key=lambda path: str(path).lower(),
    )
    if not source_files:
        raise ValueError("선택한 폴더와 하위 폴더에 PDF 또는 Word 파일이 없습니다.")

    markdown_dir = output / "markdown"
    structured_dir = output / "structured"
    cache_dir = output / ".cache" / "extracted"
    markdown_dir.mkdir(parents=True, exist_ok=True)
    structured_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    documents = []
    errors = []
    warnings = []
    for index, file_path in enumerate(source_files, start=1):
        relative_source_path = file_path.relative_to(source)
        relative_path = relative_source_path.as_posix()
        if on_progress:
            on_progress(index - 1, len(source_files), relative_path)
        if on_log:
            on_log("[{}/{}] 처리: {}".format(index, len(source_files), relative_path))
        try:
            sha256 = _file_sha256(file_path)
            language_key = hashlib.sha256(ocr_language.encode("utf-8")).hexdigest()[:8]
            format_key = "" if file_path.suffix.lower() == ".pdf" else file_path.suffix.lower()
            cache_path = cache_dir / "{}-{}{}.json".format(sha256, language_key, format_key)
            if cache_path.is_file():
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if cached.get("cache_version") != CACHE_VERSION:
                    cached = _extract_document(
                        file_path, tesseract_path, ocr_language, pdf_password
                    )
                    _write_json(cache_path, cached)
                else:
                    if on_log:
                        on_log("  기존 추출 캐시 재사용")
            else:
                cached = _extract_document(
                    file_path, tesseract_path, ocr_language, pdf_password
                )
                _write_json(cache_path, cached)

            safe_name = "{}{}-{}".format(file_path.stem, format_key, sha256[:12])
            markdown_path = markdown_dir / relative_source_path.parent / (safe_name + ".md")
            json_path = structured_dir / relative_source_path.parent / (safe_name + ".json")
            markdown_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.parent.mkdir(parents=True, exist_ok=True)
            document = {
                "doc_id": hashlib.sha256(
                    (relative_path + "\0" + sha256).encode("utf-8")
                ).hexdigest(),
                "sha256": sha256,
                "path": (Path("markdown") / relative_source_path.parent / (safe_name + ".md")).as_posix(),
                "title": file_path.stem,
                "size_bytes": file_path.stat().st_size,
                "source_path": relative_path,
                "carrier": _carrier_for_path(relative_path),
                "modified": datetime.fromtimestamp(file_path.stat().st_mtime).date().isoformat(),
                "pages": cached["pages"],
            }
            document["status"] = (
                "ocr" if any(page["used_ocr"] for page in cached["pages"]) else "native"
            )
            _write_json(json_path, {
                "title": document["title"],
                "carrier": document["carrier"],
                "source_path": relative_path,
                "sha256": sha256,
                "modified": document["modified"],
                "status": document["status"],
                "pages": cached["pages"],
            })
            markdown_path.write_text(
                _build_markdown(
                    document["title"],
                    relative_path,
                    document["modified"],
                    document["carrier"],
                    cached["pages"],
                ),
                encoding="utf-8",
            )
            for page in cached["pages"]:
                for warning in page.get("warnings", []):
                    warnings.append({
                        "file": relative_path,
                        "page": page["page"],
                        "message": warning,
                    })
            documents.append(document)
        except Exception as exc:
            errors.append({"file": relative_path, "message": str(exc)})
            if on_log:
                on_log("  오류: {}".format(exc))
        finally:
            if on_progress:
                on_progress(index, len(source_files), relative_path)

    existing_database = latest_database(output)
    database_path = existing_database
    chunk_count = None
    if documents:
        database_path = new_database_path(output)
        if on_log:
            if errors:
                on_log(
                    "오류가 있는 문서를 제외하고 부분 DB를 생성합니다 "
                    "(성공: {}, 제외: {}).".format(len(documents), len(errors))
                )
            else:
                on_log("DB 생성 및 무결성 검사 중...")
        try:
            chunk_count = _build_database(database_path, documents)
            if on_log:
                on_log("DB 갱신 완료: {}".format(database_path))
        except Exception as exc:
            errors.append({"file": database_path.name, "message": str(exc)})
            if existing_database.is_file():
                database_path = existing_database
            if on_log:
                on_log("DB 생성 실패: {}".format(exc))
    elif on_log:
        if existing_database.is_file():
            on_log("오류가 있어 기존 DB를 유지했습니다. 오류를 해결한 뒤 다시 실행하세요.")
        else:
            on_log("오류가 있어 DB를 생성하지 않았습니다. 오류를 해결한 뒤 다시 실행하세요.")

    report = {
        "completed_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "source_dir": str(source),
        "output_dir": str(output),
        "document_count": len(source_files),
        "pdf_count": sum(1 for path in source_files if path.suffix.lower() == ".pdf"),
        "processed_count": len(documents),
        "excluded_count": len(errors),
        "chunk_count": chunk_count,
        "database_updated": chunk_count is not None,
        "database_path": str(database_path),
        "errors": errors,
        "review_warnings": warnings,
    }
    _write_json(output / "reports" / "latest-run.json", report)
    if on_progress:
        on_progress(len(source_files), len(source_files), "완료")
    return report
