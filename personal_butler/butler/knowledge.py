from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import Settings
from .storage import insert_finance_record, insert_schedule_record, upsert_document


SUPPORTED_EXTENSIONS = {".md", ".markdown", ".txt", ".csv", ".json", ".pdf"}


@dataclass
class ImportStats:
    scanned: int = 0
    imported_documents: int = 0
    skipped_duplicates: int = 0
    finance_records: int = 0
    schedule_records: int = 0
    errors: list[str] | None = None

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []

    def merge(self, other: "ImportStats") -> None:
        self.scanned += other.scanned
        self.imported_documents += other.imported_documents
        self.skipped_duplicates += other.skipped_duplicates
        self.finance_records += other.finance_records
        self.schedule_records += other.schedule_records
        self.errors.extend(other.errors or [])


def _read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(errors="ignore")


def _read_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ModuleNotFoundError as exc:
        raise RuntimeError("PDF ?????????????python -m pip install pypdf") from exc

    reader = PdfReader(str(path))
    parts: list[str] = []
    for index, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        text = text.strip()
        if text:
            parts.append(f"# ? {index} ?\n{text}")
    content = "\n\n".join(parts).strip()
    if not content:
        raise ValueError("PDF ??????????????????????? OCR ????")
    return content


def _read_document_content(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        return _read_pdf_text(path)
    return _read_text(path)


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _title_from_content(path: Path, content: str) -> str:
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("#"):
            return line.lstrip("#").strip() or path.stem
        if line:
            return line[:60]
    return path.stem


def _iter_files(root: Path) -> Iterable[Path]:
    if root.is_file():
        if root.suffix.lower() in SUPPORTED_EXTENSIONS:
            yield root
        return
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            yield path


def _normalise_amount(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def _pick(row: dict[str, Any], *names: str, default: str | None = None) -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for name in names:
        if name in row:
            return row[name]
        value = lower_map.get(name.lower())
        if value is not None:
            return value
    return default


def _csv_rows(path: Path) -> list[dict[str, Any]]:
    text = _read_text(path)
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample)
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(text.splitlines(), dialect=dialect)
    return [dict(row) for row in reader]


def _json_rows(path: Path) -> list[dict[str, Any]]:
    data = json.loads(_read_text(path))
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for key in ("items", "records", "data"):
            if isinstance(data.get(key), list):
                return [row for row in data[key] if isinstance(row, dict)]
        return [data]
    return []


def _load_rows(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".csv":
        return _csv_rows(path)
    if path.suffix.lower() == ".json":
        return _json_rows(path)
    return []


def _import_as_document(settings: Settings, doc_type: str, path: Path, stats: ImportStats) -> None:
    content = _read_document_content(path)
    title = path.stem if path.suffix.lower() == ".pdf" else _title_from_content(path, content)
    inserted = upsert_document(
        settings.db_path,
        doc_type=doc_type,
        title=title,
        source_path=str(path),
        content=content,
        content_hash=_content_hash(content),
        metadata={"extension": path.suffix.lower()},
    )
    if inserted:
        stats.imported_documents += 1
    else:
        stats.skipped_duplicates += 1


def _import_finance_rows(settings: Settings, path: Path, stats: ImportStats) -> None:
    for row in _load_rows(path):
        amount = _normalise_amount(_pick(row, "amount", "金额", "money", "price"))
        if amount is None:
            continue
        insert_finance_record(
            settings.db_path,
            {
                "record_date": _pick(row, "date", "日期", "record_date", "time", "时间"),
                "category": _pick(row, "category", "分类", "type", "类别"),
                "amount": amount,
                "currency": _pick(row, "currency", "币种", default="CNY"),
                "account": _pick(row, "account", "账户", "wallet", "卡"),
                "note": _pick(row, "note", "备注", "description", "说明"),
                "source_path": str(path),
            },
        )
        stats.finance_records += 1


def _import_schedule_rows(settings: Settings, path: Path, stats: ImportStats) -> None:
    for row in _load_rows(path):
        title = _pick(row, "title", "标题", "event", "事项", "日程", "name")
        if not title:
            continue
        insert_schedule_record(
            settings.db_path,
            {
                "start_time": _pick(row, "start_time", "start", "开始时间", "开始", "date", "日期", "time", "时间"),
                "end_time": _pick(row, "end_time", "end", "结束时间", "结束"),
                "title": str(title),
                "location": _pick(row, "location", "地点", "地址"),
                "note": _pick(row, "note", "备注", "description", "说明"),
                "source_path": str(path),
            },
        )
        stats.schedule_records += 1


def import_path(settings: Settings, doc_type: str, source: Path) -> ImportStats:
    stats = ImportStats()
    source = source.resolve()
    if not source.exists():
        stats.errors.append(f"路径不存在：{source}")
        return stats

    if source.is_file() and source.suffix.lower() not in SUPPORTED_EXTENSIONS:
        stats.errors.append(f"?????????{source.suffix or '????'}??????{', '.join(sorted(SUPPORTED_EXTENSIONS))}")
        return stats

    for path in _iter_files(source):
        stats.scanned += 1
        try:
            _import_as_document(settings, doc_type, path, stats)
            if doc_type == "finance_records" and path.suffix.lower() in {".csv", ".json"}:
                _import_finance_rows(settings, path, stats)
            elif doc_type == "schedule_records" and path.suffix.lower() in {".csv", ".json"}:
                _import_schedule_rows(settings, path, stats)
        except Exception as exc:  # noqa: BLE001 - CLI should continue importing other files.
            stats.errors.append(f"{path}: {exc}")
    return stats


def import_kind(settings: Settings, kind: str, source: Path | None = None) -> ImportStats:
    mapping = {
        "learning_notes": settings.get_path("knowledge.learning_notes_dir"),
        "finance_records": settings.get_path("knowledge.finance_records_dir"),
        "schedule_records": settings.get_path("knowledge.schedule_records_dir"),
    }
    stats = ImportStats()
    if kind == "all":
        for doc_type, default_path in mapping.items():
            stats.merge(import_path(settings, doc_type, default_path))
        return stats
    if kind not in mapping:
        stats.errors.append(f"未知资料类型：{kind}")
        return stats
    return import_path(settings, kind, source or mapping[kind])

