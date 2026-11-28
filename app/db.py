"""SQLite storage: file rows, page text, and an FTS5 trigram index."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    page_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    error TEXT,
    source TEXT NOT NULL DEFAULT 'upload',
    source_url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY,
    file_id TEXT NOT NULL,
    page_num INTEGER NOT NULL,
    method TEXT NOT NULL,
    text TEXT NOT NULL,
    UNIQUE(file_id, page_num)
);

CREATE INDEX IF NOT EXISTS idx_pages_file ON pages(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    file_id UNINDEXED,
    page_num UNINDEXED,
    method UNINDEXED,
    text,
    tokenize = 'trigram case_sensitive 0'
);
"""

FILE_COLUMNS = {
    "filename",
    "size_bytes",
    "sha256",
    "page_count",
    "status",
    "progress",
    "detail",
    "error",
    "source",
    "source_url",
    "languages",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=8000")
        self._conn = conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
            if "languages" not in columns:
                conn.execute("ALTER TABLE files ADD COLUMN languages TEXT")

    def checkpoint(self) -> None:
        with self._lock:
            if self._conn is None:
                return
            self._conn.commit()
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def vacuum(self) -> None:
        """Shrink the file after deletes. VACUUM cannot run inside a transaction."""
        with self._lock:
            if self._conn is None:
                return
            self._conn.commit()
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            try:
                self._conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('optimize')")
                self._conn.commit()
            except sqlite3.OperationalError:
                self._conn.rollback()
            previous = self._conn.isolation_level
            self._conn.isolation_level = None
            try:
                self._conn.execute("VACUUM")
            finally:
                self._conn.isolation_level = previous

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if self._conn is None:
            raise RuntimeError("database is not open")
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def get_file(self, file_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()

    def list_files(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT f.*,
                        COALESCE((SELECT COUNT(*) FROM pages p
                                  WHERE p.file_id = f.id AND p.method = 'text'), 0) AS text_pages,
                        COALESCE((SELECT COUNT(*) FROM pages p
                                  WHERE p.file_id = f.id AND p.method = 'ocr'), 0) AS ocr_pages
                    FROM files f
                    ORDER BY f.created_at DESC
                    """
                )
            )

    def insert_file(self, **fields: object) -> None:
        fields["created_at"] = fields.get("created_at") or utc_now()
        fields["updated_at"] = utc_now()
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO files ({columns}) VALUES ({placeholders})",
                tuple(fields.values()),
            )

    def update_file(self, file_id: str, **fields: object) -> None:
        unknown = set(fields) - FILE_COLUMNS
        if unknown:
            raise ValueError(f"unknown file fields: {sorted(unknown)}")
        if not fields:
            return
        fields["updated_at"] = utc_now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE files SET {assignments} WHERE id = ?",
                (*fields.values(), file_id),
            )

    def find_by_hash(self, digest: str, exclude_id: str | None = None) -> sqlite3.Row | None:
        with self.connect() as conn:
            if exclude_id:
                return conn.execute(
                    """
                    SELECT * FROM files
                    WHERE sha256 = ? AND id != ? AND status != 'error'
                    ORDER BY created_at
                    LIMIT 1
                    """,
                    (digest, exclude_id),
                ).fetchone()
            return conn.execute(
                """
                SELECT * FROM files
                WHERE sha256 = ? AND status != 'error'
                ORDER BY created_at
                LIMIT 1
                """,
                (digest,),
            ).fetchone()

    def count_active(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM files WHERE status != 'error'"
            ).fetchone()
            return int(row["n"])

    def total_bytes(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) AS n FROM files"
            ).fetchone()
            return int(row["n"])

    def replace_pages(self, file_id: str, pages: list[tuple[int, str, str]]) -> bool:
        """Replace page rows and the trigram index for one file.

        Returns False when the file was deleted, so a worker that is still
        reading cannot publish pages for a file that has left the library.
        """
        with self.connect() as conn:
            exists = conn.execute("SELECT 1 FROM files WHERE id = ?", (file_id,)).fetchone()
            if exists is None:
                return False
            conn.execute("DELETE FROM pages_fts WHERE file_id = ?", (file_id,))
            conn.execute("DELETE FROM pages WHERE file_id = ?", (file_id,))
            for page_num, method, text in pages:
                conn.execute(
                    """
                    INSERT INTO pages (file_id, page_num, method, text)
                    VALUES (?, ?, ?, ?)
                    """,
                    (file_id, page_num, method, text),
                )
                if len(text) >= 3:
                    conn.execute(
                        """
                        INSERT INTO pages_fts (file_id, page_num, method, text)
                        VALUES (?, ?, ?, ?)
                        """,
                        (file_id, page_num, method, text),
                    )
        return True

    def ready_files(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    "SELECT * FROM files WHERE status = 'ready' ORDER BY created_at"
                )
            )

    def page_texts(self, file_id: str) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT text FROM pages WHERE file_id = ? ORDER BY page_num",
                (file_id,),
            ).fetchall()
        return [row["text"] for row in rows]

    def page_summaries(self, file_id: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT page_num, method, LENGTH(text) AS chars, SUBSTR(text, 1, 240) AS preview
                    FROM pages
                    WHERE file_id = ?
                    ORDER BY page_num
                    """,
                    (file_id,),
                )
            )

    def delete_file(self, file_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM pages_fts WHERE file_id = ?", (file_id,))
            conn.execute("DELETE FROM pages WHERE file_id = ?", (file_id,))
            conn.execute("DELETE FROM files WHERE id = ?", (file_id,))

    def stuck_files(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT * FROM files
                    WHERE status NOT IN ('ready', 'error')
                    ORDER BY created_at
                    """
                )
            )
