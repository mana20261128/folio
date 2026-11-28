"""Optional persistence to a Hugging Face dataset repo.

Free Spaces wipe the disk when they sleep. When both HF_TOKEN and DATASET_REPO
are set, the library is restored on startup and pushed back after changes.
"""

from __future__ import annotations

import logging
import threading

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
]


class DatasetSync:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.last_error: str | None = None
        self.last_ok: str | None = None
        self.schedule_count = 0
        self._timer: threading.Timer | None = None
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
            self.last_ok = "restored"
            self.last_error = None
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Dataset restore failed, starting with the local disk: %s", exc)

    def schedule(self) -> None:
        """Queue one dataset push. Repeated calls share that push."""
        with self._lock:
            self.schedule_count += 1
            if not self.enabled:
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(3.0, self._push)
            self._timer.daemon = True
            self._timer.start()

    def _push(self) -> None:
        if not self.enabled:
            return
        try:
            self.db.checkpoint()
            from huggingface_hub import HfApi

            api = HfApi(token=self.settings.hf_token)
            api.upload_folder(
                folder_path=str(self.settings.data_dir),
                repo_id=self.settings.dataset_repo,
                repo_type="dataset",
                token=self.settings.hf_token,
                ignore_patterns=_IGNORE,
                commit_message="Update Folio library",
            )
            self.last_ok = utc_now()
            self.last_error = None
            log.info("Pushed library to %s", self.settings.dataset_repo)
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Dataset push failed: %s", exc)
