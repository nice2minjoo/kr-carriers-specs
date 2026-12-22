import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple


SUPPORTED_SUFFIXES = (".pdf", ".doc", ".docx")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _connect(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(database))
    connection.row_factory = sqlite3.Row
    return connection


def _uses_mcp_schema(connection: sqlite3.Connection) -> bool:
    return "path" in {
        row[1] for row in connection.execute("PRAGMA table_info(documents)").fetchall()
    }


def database_summary(database: Path, check_integrity: bool = True) -> Dict[str, Any]:
    summary = {
        "exists": database.is_file(),
        "document_count": 0,
        "chunk_count": 0,
        "page_count": 0,
        "ocr_page_count": 0,
        "size_bytes": 0,
        "modified": "",
        "integrity": "DB 없음",
        "carrier_counts": {},
        "average_chunks": 0.0,
    }
    if not database.is_file():
        return summary

    summary["size_bytes"] = database.stat().st_size
    summary["modified"] = database.stat().st_mtime
    with closing(_connect(database)) as connection:
        mcp_schema = _uses_mcp_schema(connection)
        summary["document_count"] = connection.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0]
        summary["chunk_count"] = connection.execute(
            "SELECT COUNT(*) FROM chunks"
        ).fetchone()[0]
        if mcp_schema:
            summary["page_count"] = connection.execute(
                "SELECT COALESCE(SUM(pages), 0) FROM documents"
            ).fetchone()[0]
            summary["ocr_page_count"] = connection.execute(
                "SELECT COALESCE(SUM(ocr_page_count), 0) FROM documents"
            ).fetchone()[0]
        else:
            summary["page_count"] = connection.execute(
                "SELECT COUNT(*) FROM pages"
            ).fetchone()[0]
            summary["ocr_page_count"] = connection.execute(
                "SELECT COUNT(*) FROM pages WHERE used_ocr = 1"
            ).fetchone()[0]
        summary["carrier_counts"] = dict(connection.execute(
            "SELECT carrier, COUNT(*) FROM documents GROUP BY carrier ORDER BY carrier"
        ).fetchall())
        summary["average_chunks"] = (
            summary["chunk_count"] / summary["document_count"]
            if summary["document_count"]
            else 0.0
        )
        if check_integrity:
            summary["integrity"] = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]
        else:
            summary["integrity"] = "검사 대기"
    return summary


def search_documents(
    database: Path,
    query: str = "",
    carrier: str = "",
    limit: int = 200,
    offset: int = 0,
    search_content: bool = True,
) -> List[Dict[str, Any]]:
    if not database.is_file():
        return []
    with closing(_connect(database)) as connection:
        mcp_schema = _uses_mcp_schema(connection)
    if not mcp_schema:
        return _search_legacy_documents(
            database, query, carrier, limit, offset, search_content
        )
    clauses = []
    parameters: List[Any] = []
    if query.strip():
        pattern = "%{}%".format(query.strip())
        if search_content:
            fts_query = '"{}"'.format(query.strip().replace('"', '""'))
            clauses.append(
                "(title LIKE ? OR source_path LIKE ? OR "
                "id IN (SELECT c.document_id FROM chunks c JOIN chunks_fts f "
                "ON f.rowid = c.id WHERE chunks_fts MATCH ?))"
            )
            parameters.extend([pattern, pattern, fts_query])
        else:
            clauses.append("(title LIKE ? OR source_path LIKE ?)")
            parameters.extend([pattern, pattern])
    if carrier and carrier != "전체":
        clauses.append("carrier = ?")
        parameters.append(
            {"skt": "SKT", "kt": "KT", "lgu": "LGU+"}.get(carrier, carrier)
        )
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    parameters.extend([max(1, min(limit, 1000)), max(0, offset)])
    with closing(_connect(database)) as connection:
        match_page = "NULL"
        excerpt = "NULL"
        match_parameters: List[Any] = []
        if query.strip() and search_content:
            fts_query = '"{}"'.format(query.strip().replace('"', '""'))
            match_page = (
                "(SELECT c.page_number FROM chunks c JOIN chunks_fts f ON f.rowid = c.id "
                "WHERE chunks_fts MATCH ? AND c.document_id = documents.id LIMIT 1)"
            )
            excerpt = (
                "(SELECT snippet(chunks_fts, 0, '[', ']', ' … ', 20) FROM chunks c "
                "JOIN chunks_fts ON chunks_fts.rowid = c.id "
                "WHERE chunks_fts MATCH ? AND c.document_id = documents.id LIMIT 1)"
            )
            match_parameters.extend([fts_query, fts_query])
        rows = connection.execute(
            """
            SELECT title, source_path, carrier, status, pages AS page_count,
                   ocr_page_count, modified, sha256,
                   {} AS match_page, {} AS excerpt
            FROM documents
            {} ORDER BY source_path LIMIT ? OFFSET ?
            """.format(match_page, excerpt, where),
            match_parameters + parameters,
        ).fetchall()
    return [dict(row) for row in rows]


def _search_legacy_documents(
    database: Path,
    query: str,
    carrier: str,
    limit: int,
    offset: int,
    search_content: bool,
) -> List[Dict[str, Any]]:
    clauses = []
    parameters: List[Any] = []
    if query.strip():
        pattern = "%{}%".format(query.strip())
        if search_content:
            clauses.append(
                "(title LIKE ? OR source_path LIKE ? OR doc_id IN "
                "(SELECT doc_id FROM chunks_fts WHERE chunks_fts MATCH ?))"
            )
            parameters.extend(
                [pattern, pattern, '"{}"'.format(query.strip().replace('"', '""'))]
            )
        else:
            clauses.append("(title LIKE ? OR source_path LIKE ?)")
            parameters.extend([pattern, pattern])
    if carrier and carrier != "전체":
        clauses.append("carrier = ?")
        parameters.append({"SKT": "skt", "KT": "kt", "LGU+": "lgu"}.get(carrier, carrier))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    parameters.extend([max(1, min(limit, 1000)), max(0, offset)])
    with closing(_connect(database)) as connection:
        rows = connection.execute(
            """
            SELECT title, source_path, carrier, status, page_count,
                   ocr_page_count, modified, sha256, NULL AS match_page, NULL AS excerpt
            FROM documents
            {} ORDER BY source_path LIMIT ? OFFSET ?
            """.format(where),
            parameters,
        ).fetchall()
    return [dict(row) for row in rows]


def count_documents(
    database: Path,
    query: str = "",
    carrier: str = "",
    search_content: bool = True,
) -> int:
    if not database.is_file():
        return 0
    with closing(_connect(database)) as connection:
        mcp_schema = _uses_mcp_schema(connection)
    if not mcp_schema:
        return sum(
            1 for _ in _search_legacy_documents(
                database, query, carrier, 1000000, 0, search_content
            )
        )
    clauses = []
    parameters: List[Any] = []
    if query.strip():
        pattern = "%{}%".format(query.strip())
        if search_content:
            fts_query = '"{}"'.format(query.strip().replace('"', '""'))
            clauses.append(
                "(title LIKE ? OR source_path LIKE ? OR "
                "id IN (SELECT c.document_id FROM chunks c JOIN chunks_fts f "
                "ON f.rowid = c.id WHERE chunks_fts MATCH ?))"
            )
            parameters.extend([pattern, pattern, fts_query])
        else:
            clauses.append("(title LIKE ? OR source_path LIKE ?)")
            parameters.extend([pattern, pattern])
    if carrier and carrier != "전체":
        clauses.append("carrier = ?")
        parameters.append(
            {"skt": "SKT", "kt": "KT", "lgu": "LGU+"}.get(carrier, carrier)
        )
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with closing(_connect(database)) as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM documents {}".format(where), parameters
        ).fetchone()[0]


def detect_changes(source: Path, database: Path) -> List[Dict[str, str]]:
    current_files = {
        path.relative_to(source).as_posix(): path
        for path in source.rglob("*")
        if path.is_file()
        and path.suffix.lower() in SUPPORTED_SUFFIXES
        and not (path.suffix.lower() in (".doc", ".docx") and path.name.startswith("~$"))
    } if source.is_dir() else {}

    stored: Dict[str, str] = {}
    if database.is_file():
        with closing(_connect(database)) as connection:
            stored = dict(connection.execute(
                "SELECT source_path, sha256 FROM documents"
            ).fetchall())

    changes = []
    for relative_path, path in sorted(current_files.items()):
        previous_hash = stored.get(relative_path)
        if previous_hash is None:
            state = "추가"
        elif previous_hash != _file_sha256(path):
            state = "변경"
        else:
            continue
        changes.append({"state": state, "source_path": relative_path})
    for relative_path in sorted(set(stored) - set(current_files)):
        changes.append({"state": "삭제", "source_path": relative_path})
    return changes


def output_paths_for_document(output: Path, source_path: str) -> Tuple[Path, Path]:
    relative = Path(source_path)
    stem = relative.stem
    markdown_parent = output / "markdown" / relative.parent
    structured_parent = output / "structured" / relative.parent
    markdown = next(iter(sorted(markdown_parent.glob("{}*-*.md".format(stem)))), None)
    structured = next(iter(sorted(structured_parent.glob("{}*-*.json".format(stem)))), None)
    return markdown or markdown_parent, structured or structured_parent
def latest_database(output: Path) -> Path:
    candidates = []
    legacy = output / "specs.sqlite3"
    if legacy.is_file():
        candidates.append(legacy)
    if output.is_dir():
        candidates.extend(
            path
            for path in output.glob("specs_*.sqlite3")
            if path.is_file()
        )
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else legacy


def new_database_path(output: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = output / "specs_{}.sqlite3".format(stamp)
    sequence = 1
    while target.exists():
        target = output / "specs_{}_{:02d}.sqlite3".format(stamp, sequence)
        sequence += 1
    return target
