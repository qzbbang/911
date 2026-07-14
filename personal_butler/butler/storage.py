from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path) -> None:
    with connect(db_path) as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_type TEXT NOT NULL,
                title TEXT NOT NULL,
                source_path TEXT,
                content TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                UNIQUE(doc_type, content_hash)
            );

            CREATE TABLE IF NOT EXISTS finance_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_date TEXT,
                category TEXT,
                amount REAL,
                currency TEXT,
                account TEXT,
                note TEXT,
                source_path TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS schedule_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                start_time TEXT,
                end_time TEXT,
                title TEXT NOT NULL,
                location TEXT,
                note TEXT,
                source_path TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS prompts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                variables_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS news_digests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                digest_date TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );
            """
        )


def upsert_document(
    db_path: Path,
    *,
    doc_type: str,
    title: str,
    source_path: str,
    content: str,
    content_hash: str,
    metadata: dict[str, Any] | None = None,
) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO documents
            (doc_type, title, source_path, content, content_hash, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_type,
                title,
                source_path,
                content,
                content_hash,
                json.dumps(metadata or {}, ensure_ascii=False),
                now_iso(),
            ),
        )
        return cur.rowcount > 0


def insert_finance_record(db_path: Path, row: dict[str, Any]) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO finance_records
            (record_date, category, amount, currency, account, note, source_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.get("record_date"),
                row.get("category"),
                row.get("amount"),
                row.get("currency") or "CNY",
                row.get("account"),
                row.get("note"),
                row.get("source_path"),
                now_iso(),
            ),
        )


def insert_schedule_record(db_path: Path, row: dict[str, Any]) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO schedule_records
            (start_time, end_time, title, location, note, source_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.get("start_time"),
                row.get("end_time"),
                row.get("title") or "未命名日程",
                row.get("location"),
                row.get("note"),
                row.get("source_path"),
                now_iso(),
            ),
        )


def upsert_prompt(
    db_path: Path,
    *,
    name: str,
    title: str,
    tags: Iterable[str],
    body: str,
    variables: Iterable[str],
) -> None:
    tags_value = ",".join([tag.strip() for tag in tags if tag.strip()])
    variables_value = json.dumps([v.strip() for v in variables if v.strip()], ensure_ascii=False)
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO prompts (name, title, tags, body, variables_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                title=excluded.title,
                tags=excluded.tags,
                body=excluded.body,
                variables_json=excluded.variables_json,
                updated_at=excluded.updated_at
            """,
            (name, title, tags_value, body, variables_value, now_iso()),
        )


def list_prompts(db_path: Path) -> list[sqlite3.Row]:
    with connect(db_path) as conn:
        return list(conn.execute("SELECT name, title, tags, updated_at FROM prompts ORDER BY name"))


def get_prompt(db_path: Path, name: str) -> sqlite3.Row | None:
    with connect(db_path) as conn:
        return conn.execute("SELECT * FROM prompts WHERE name = ?", (name,)).fetchone()


def insert_news_digest(
    db_path: Path,
    *,
    digest_date: str,
    title: str,
    content: str,
    sources: list[dict[str, Any]],
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO news_digests (digest_date, title, content, sources_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (digest_date, title, content, json.dumps(sources, ensure_ascii=False), now_iso()),
        )

