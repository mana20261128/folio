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

CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    name_en TEXT NOT NULL,
    name_th TEXT NOT NULL,
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    email_verified INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    csrf_token TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS email_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    new_email TEXT,
    expires_at TEXT NOT NULL,
    used_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    user_id TEXT,
    email TEXT,
    event TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_views (
    id INTEGER PRIMARY KEY,
    file_id TEXT NOT NULL,
    user_id TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_views_file ON file_views(file_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, created_at);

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
    "group_id",
    "owner_id",
}

OTHER_GROUP_ID = "other"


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
            if "group_id" not in columns:
                conn.execute("ALTER TABLE files ADD COLUMN group_id TEXT DEFAULT 'other'")
            if "owner_id" not in columns:
                conn.execute("ALTER TABLE files ADD COLUMN owner_id TEXT")
            conn.execute(
                """
                INSERT OR IGNORE INTO groups (id, slug, name_en, name_th, builtin, created_at)
                VALUES ('other', 'other', 'Other', 'อื่นๆ', 1, ?)
                """,
                (utc_now(),),
            )
            conn.execute("UPDATE files SET group_id = 'other' WHERE group_id IS NULL OR group_id = ''")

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
                                  WHERE p.file_id = f.id AND p.method = 'ocr'), 0) AS ocr_pages,
                        COALESCE((SELECT COUNT(*) FROM file_views v
                                  WHERE v.file_id = f.id), 0) AS view_count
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

    def list_groups(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT g.*,
                        (SELECT COUNT(*) FROM files f WHERE f.group_id = g.id) AS file_count
                    FROM groups g
                    ORDER BY g.builtin DESC, g.name_en
                    """
                )
            )

    def get_group(self, group_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()

    def create_group(self, group_id: str, slug: str, name_en: str, name_th: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO groups (id, slug, name_en, name_th, builtin, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (group_id, slug, name_en, name_th, utc_now()),
            )

    def rename_group(self, group_id: str, name_en: str, name_th: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT builtin FROM groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return False
            conn.execute(
                "UPDATE groups SET name_en = ?, name_th = ? WHERE id = ?",
                (name_en, name_th, group_id),
            )
            return True

    def delete_group(self, group_id: str) -> bool:
        """Move the group's files to Other, then remove the group. Other cannot be removed."""
        if group_id == OTHER_GROUP_ID:
            return False
        with self.connect() as conn:
            row = conn.execute("SELECT builtin FROM groups WHERE id = ?", (group_id,)).fetchone()
            if row is None or row["builtin"]:
                return False
            conn.execute(
                "UPDATE files SET group_id = ? WHERE group_id = ?",
                (OTHER_GROUP_ID, group_id),
            )
            conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            return True

    def create_user(self, **fields: object) -> None:
        fields.setdefault("created_at", utc_now())
        fields.setdefault("updated_at", utc_now())
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO users ({columns}) VALUES ({placeholders})",
                tuple(fields.values()),
            )

    def get_user(self, user_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    def get_user_by_email(self, email: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    def list_users(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(conn.execute("SELECT * FROM users ORDER BY created_at"))

    def update_user(self, user_id: str, **fields: object) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE users SET {assignments} WHERE id = ?",
                (*fields.values(), user_id),
            )

    def delete_user(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE files SET owner_id = NULL WHERE owner_id = ?", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))

    def create_session(self, token_hash: str, user_id: str, csrf_token: str, expires_at: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (token_hash, user_id, csrf_token, expires_at, utc_now()),
            )

    def session_user(self, token_hash: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT u.*, s.csrf_token, s.expires_at AS session_expires
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()

    def delete_session(self, token_hash: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def create_email_token(self, token_hash: str, user_id: str, purpose: str, expires_at: str, new_email: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO email_tokens (token_hash, user_id, purpose, new_email, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (token_hash, user_id, purpose, new_email, expires_at),
            )

    def take_email_token(self, token_hash: str, purpose: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM email_tokens
                WHERE token_hash = ? AND purpose = ? AND used_at IS NULL
                """,
                (token_hash, purpose),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] < utc_now():
                return None
            conn.execute(
                "UPDATE email_tokens SET used_at = ? WHERE token_hash = ?",
                (utc_now(), token_hash),
            )
            return row

    def add_audit(self, user_id: str | None, email: str | None, event: str, ip: str | None, user_agent: str | None) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (user_id, email, event, ip, user_agent, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, email, event, ip, (user_agent or "")[:300], utc_now()),
            )

    def list_audit(self, user_id: str | None = None, limit: int = 20, offset: int = 0) -> tuple[list[sqlite3.Row], int]:
        with self.connect() as conn:
            where = "WHERE user_id = ?" if user_id else ""
            params: tuple = (user_id,) if user_id else ()
            total = conn.execute(f"SELECT COUNT(*) AS n FROM audit_log {where}", params).fetchone()["n"]
            rows = list(
                conn.execute(
                    f"""
                    SELECT * FROM audit_log {where}
                    ORDER BY created_at DESC LIMIT ? OFFSET ?
                    """,
                    (*params, limit, offset),
                )
            )
            return rows, int(total)

    def add_view(self, file_id: str, user_id: str | None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO file_views (file_id, user_id, created_at) VALUES (?, ?, ?)",
                (file_id, user_id, utc_now()),
            )

    def view_stats(self) -> dict:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM file_views").fetchone()["n"]
            by_file = list(
                conn.execute(
                    """
                    SELECT f.id, f.filename, f.group_id, COUNT(v.id) AS views
                    FROM files f LEFT JOIN file_views v ON v.file_id = f.id
                    GROUP BY f.id
                    ORDER BY views DESC, f.filename
                    LIMIT 50
                    """
                )
            )
            by_group = list(
                conn.execute(
                    """
                    SELECT g.id, g.name_en, g.name_th, COUNT(v.id) AS views
                    FROM groups g
                    LEFT JOIN files f ON f.group_id = g.id
                    LEFT JOIN file_views v ON v.file_id = f.id
                    GROUP BY g.id
                    ORDER BY views DESC, g.name_en
                    """
                )
            )
            since = conn.execute(
                "SELECT date('now', '-29 days') AS day"
            ).fetchone()["day"]
            days = list(
                conn.execute(
                    """
                    SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS views
                    FROM file_views
                    WHERE substr(created_at, 1, 10) >= ?
                    GROUP BY day
                    ORDER BY day
                    """,
                    (since,),
                )
            )
            return {"total": int(total), "by_file": by_file, "by_group": by_group, "days": days, "since": since}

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
