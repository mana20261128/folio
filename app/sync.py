"""Optional persistence to a Hugging Face dataset repo.

Free Spaces wipe the disk when they sleep. When both HF_TOKEN and DATASET_REPO
are set, the library is restored on startup and pushed back after changes.
The push mirrors the local shelf: PDFs and thumbnails that were deleted locally
are deleted from the dataset in the same commit.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path

from app.config import Settings
from app.db import Database, utc_now

log = logging.getLogger("folio.sync")

_IGNORE = [
    "*.part",
    "*.db-wal",
    "*.db-shm",
    ".cache/**",
    "**/.cache/**",
    ".huggingface/**",
    "pagecache/**",
    "**/pagecache/**",
]

# Remote files under these globs are deleted unless the same path is uploaded again.
MIRROR_DELETE_PATTERNS = ["pdfs/**", "thumbs/**", "pdfs/*", "thumbs/*"]


def referenced_relpaths(db_path: Path) -> set[str] | None:
    """Paths that belong to the current library. None if the index cannot be read."""
    if not db_path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        try:
            rows = conn.execute("SELECT id FROM files").fetchall()
        except sqlite3.Error:
            return None
    finally:
        conn.close()
    keep = {"library.db"}
    for (file_id,) in rows:
        keep.add(f"pdfs/{file_id}.pdf")
        keep.add(f"thumbs/{file_id}.jpg")
    return keep


def prune_unreferenced(data_dir: Path) -> list[Path]:
    """Remove PDFs and thumbnails that the index does not mention."""
    keep = referenced_relpaths(data_dir / "library.db")
    if keep is None:
        return []
    removed: list[Path] = []
    for folder, suffix in (("pdfs", ".pdf"), ("thumbs", ".jpg")):
        directory = data_dir / folder
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            rel = f"{folder}/{path.name}"
            if path.suffix.lower() == suffix and rel not in keep:
                path.unlink()
                removed.append(path)
            elif path.name.endswith(".part"):
                path.unlink()
                removed.append(path)
    return removed


def remote_paths_to_delete(remote_paths: list[str], data_dir: Path) -> list[str]:
    """Dataset paths for shelf files that are no longer on disk."""
    local: set[str] = set()
    for folder in ("pdfs", "thumbs"):
        directory = data_dir / folder
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            if path.is_file() and not path.name.endswith(".part"):
                local.add(path.relative_to(data_dir).as_posix())
    doomed: list[str] = []
    for remote in remote_paths:
        normalized = remote.lstrip("./")
        if normalized in {".gitattributes", "README.md", "library.db"}:
            continue
        if not (normalized.startswith("pdfs/") or normalized.startswith("thumbs/")):
            continue
        if normalized not in local:
            doomed.append(normalized)
    return doomed


PROMPT_DELAY = 3.0
SLOW_DELAY = 90.0


class DatasetSync:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.last_error: str | None = None
        self.last_ok: str | None = None
        self.schedule_count = 0
        self._timer: threading.Timer | None = None
        self._due: float | None = None
        self._pending = False
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.persistence_enabled

    def restore(self) -> None:
        if not self.enabled:
            log.info("Dataset persistence is off (set HF_TOKEN and DATASET_REPO to enable it)")
            return
        log.info("Restoring library from %s", self.settings.dataset_repo)
        try:
            from huggingface_hub import HfApi, snapshot_download

            api = HfApi(token=self.settings.hf_token)
            try:
                api.create_repo(
                    repo_id=self.settings.dataset_repo,
                    repo_type="dataset",
                    private=True,
                    exist_ok=True,
                )
            except Exception as exc:
                log.warning("Could not create the dataset repo: %s", exc)
            snapshot_download(
                repo_id=self.settings.dataset_repo,
                repo_type="dataset",
                local_dir=str(self.settings.data_dir),
                token=self.settings.hf_token,
                cache_dir="/tmp/hf-cache",
            )
            removed = prune_unreferenced(self.settings.data_dir)
            if removed:
                log.info("Ignored %s restored file(s) that are not in the library", len(removed))
            self.last_ok = "restored"
            self.last_error = None
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Dataset restore failed, starting with the local disk: %s", exc)

    def schedule(self, soon: bool = True) -> None:
        """Queue one dataset push.

        ``soon`` is for accounts, passwords, roles, and groups: the push waits
        a few seconds so a burst still becomes one commit. View counts and
        sign-in logs pass ``soon=False`` and share a push at most every 90
        seconds. A prompt request never waits behind that slower timer.
        """
        with self._lock:
            self.schedule_count += 1
            if not self.enabled:
                return
            delay = PROMPT_DELAY if soon else SLOW_DELAY
            due = time.monotonic() + delay
            if self._due is not None and self._due <= due:
                return
            if self._timer is not None:
                self._timer.cancel()
            self._due = due
            self._pending = True
            self._timer = threading.Timer(delay, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        """Push immediately if a sync is waiting. Used on SIGTERM."""
        with self._lock:
            if not self._pending:
                return
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._due = None
            self._pending = False
        self._push()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
            self._due = None
            self._pending = False
        self._push()

    def _push(self) -> None:
        if not self.enabled:
            return
        try:
            self.db.vacuum()
            from huggingface_hub import HfApi

            api = HfApi(token=self.settings.hf_token)
            api.upload_folder(
                folder_path=str(self.settings.data_dir),
                repo_id=self.settings.dataset_repo,
                repo_type="dataset",
                token=self.settings.hf_token,
                ignore_patterns=_IGNORE,
                delete_patterns=MIRROR_DELETE_PATTERNS,
                commit_message="Update Folio library",
            )
            self.last_ok = utc_now()
            self.last_error = None
            log.info("Pushed library to %s", self.settings.dataset_repo)
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Dataset push failed: %s", exc)
