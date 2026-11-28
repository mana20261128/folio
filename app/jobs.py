"""Background downloads and indexing, one file at a time."""

from __future__ import annotations

import logging
import queue
import threading
import uuid
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.ingest import hash_file, index_pdf, is_pdf
from app.links import (
    LinkError,
    download_gdrive_file,
    download_onedrive_content,
    download_url_to,
    list_gdrive_folder,
    list_onedrive_children,
    looks_like_pdf_name,
    make_session,
    parse_share_link,
)
from app.sync import DatasetSync
from app.textutil import safe_filename

log = logging.getLogger("folio.jobs")


class JobRunner:
    def __init__(self, db: Database, settings: Settings, syncer: DatasetSync):
        self.db = db
        self.settings = settings
        self.syncer = syncer
        self._queue: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cancel_lock = threading.Lock()
        self._cancelled: set[str] = set()
        self._cover_queue: list[str] = []
        self._covers_changed = False

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.alive:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="folio-indexer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def enqueue(self, file_id: str) -> None:
        self._queue.put(file_id)

    def cancel(self, file_ids: list[str]) -> None:
        """Ask the worker to abandon these files, including one it is reading now."""
        with self._cancel_lock:
            self._cancelled.update(file_ids)

    def is_cancelled(self, file_id: str) -> bool:
        with self._cancel_lock:
            return file_id in self._cancelled

    def forget_cancelled(self, file_id: str) -> None:
        with self._cancel_lock:
            self._cancelled.discard(file_id)

    def recover(self) -> None:
        for row in self.db.stuck_files():
            log.info("resuming %s (%s)", row["filename"], row["status"])
            self.enqueue(row["id"])

    def backfill_covers(self) -> None:
        """Queue designed covers for text-only files already in the library."""
        self._cover_queue = [row["id"] for row in self.db.ready_files()]
        self._covers_changed = False

    def _backfill_one(self) -> None:
        if not self._cover_queue:
            return
        file_id = self._cover_queue.pop(0)
        try:
            from app.covers import refresh_stored_cover

            if refresh_stored_cover(self.db, self.settings, file_id):
                self._covers_changed = True
        except Exception:
            log.exception("cover backfill failed for %s", file_id)
        if not self._cover_queue and self._covers_changed:
            self._covers_changed = False
            self.syncer.schedule()

    def _path(self, file_id: str) -> Path:
        return self.settings.pdf_dir / f"{file_id}.pdf"

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                file_id = self._queue.get(timeout=0.4)
            except queue.Empty:
                self._backfill_one()
                continue
            try:
                self._run(file_id)
            finally:
                self._queue.task_done()
                if self.is_cancelled(file_id):
                    self.forget_cancelled(file_id)
                else:
                    self.syncer.schedule()

    def _run(self, file_id: str) -> None:
        if self.is_cancelled(file_id):
            return
        row = self.db.get_file(file_id)
        if row is None or row["status"] in ("ready", "error"):
            return
        try:
            if str(row["source"]).endswith("-folder"):
                self._import_folder(row)
                return
            self._prepare_local_pdf(row)
            if self.is_cancelled(file_id) or self.db.get_file(file_id) is None:
                return
            index_pdf(
                self.db,
                self.settings,
                file_id,
                stop=lambda: self.is_cancelled(file_id),
            )
        except (LinkError, ValueError) as exc:
            self._fail(file_id, str(exc))
        except Exception:
            log.exception("failed to index %s", file_id)
            self._fail(file_id, "Could not read this PDF")

    def _fail(self, file_id: str, message: str) -> None:
        if self.db.get_file(file_id) is None:
            return
        path = self._path(file_id)
        if path.exists() and not is_pdf(path):
            path.unlink(missing_ok=True)
            self.db.update_file(file_id, size_bytes=0)
        self.db.update_file(file_id, status="error", progress=0, error=message[:500], detail=None)

    def _ensure_quota(self, incoming: int, file_id: str) -> None:
        current = self.db.total_bytes()
        row = self.db.get_file(file_id)
        if row is not None:
            current -= int(row["size_bytes"] or 0)
        if current + incoming > self.settings.max_total_bytes:
            raise ValueError("The library is full. Delete a file and try again.")

    def _prepare_local_pdf(self, row) -> None:
        file_id = row["id"]
        path = self._path(file_id)
        source = row["source"]
        source_url = row["source_url"]
        needs_download = source in ("gdrive", "onedrive") and source_url and (
            not path.exists() or row["status"] == "downloading"
        )
        if needs_download:
            self.db.update_file(file_id, status="downloading", progress=8, detail="Downloading", error=None)
            share = parse_share_link(source_url)
            if share.kind == "folder":
                raise LinkError("That link is a folder. Add it again so the PDFs inside can be listed.")
            if share.provider == "gdrive":
                size, name = download_gdrive_file(
                    share.resource_id,
                    path,
                    self.settings.max_upload_bytes,
                    resourcekey=share.resourcekey,
                )
            else:
                size, name = download_onedrive_content(
                    share.original_url,
                    path,
                    self.settings.max_upload_bytes,
                )
            self._ensure_quota(size, file_id)
            self.db.update_file(
                file_id,
                filename=safe_filename(name),
                size_bytes=size,
                status="queued",
                progress=14,
                detail="Queued",
            )
            return
        if not path.exists():
            raise ValueError("The PDF is no longer on disk")

    def _import_folder(self, row) -> None:
        file_id = row["id"]
        share = parse_share_link(row["source_url"] or "")
        self.db.update_file(file_id, status="downloading", progress=8, detail="Listing shared folder", error=None)
        session = make_session()
        remotes: list[tuple[str, str | None, str, str | None]] = []
        if share.provider == "gdrive":
            for drive_id, name in list_gdrive_folder(share.resource_id, session, share.resourcekey):
                if looks_like_pdf_name(name):
                    remotes.append(("gdrive", drive_id, name, None))
        else:
            for child in list_onedrive_children(share.original_url, session):
                if "folder" in child:
                    continue
                name = str(child.get("name") or "")
                file_info = child.get("file")
                mime = str(file_info.get("mimeType") or "") if isinstance(file_info, dict) else ""
                if not (name.lower().endswith(".pdf") or mime == "application/pdf"):
                    continue
                download = child.get("@content.downloadUrl") or child.get("@microsoft.graph.downloadUrl")
                if not isinstance(download, str):
                    continue
                remotes.append(("onedrive", None, name, download))

        if not remotes:
            raise LinkError(
                "No PDF files were found in that folder. Check that it is shared as anyone with the link."
            )
        if len(remotes) > self.settings.max_folder_files:
            log.warning(
                "folder has %s PDFs; importing the first %s",
                len(remotes),
                self.settings.max_folder_files,
            )
            remotes = remotes[: self.settings.max_folder_files]

        added = 0
        failed = 0
        for index, (provider, drive_id, name, download) in enumerate(remotes, start=1):
            if self._stop.is_set() or self.is_cancelled(file_id) or self.db.get_file(file_id) is None:
                break
            if self.db.count_active() >= self.settings.max_files:
                failed += 1
                break
            child_id = uuid.uuid4().hex
            source_url = f"https://drive.google.com/file/d/{drive_id}/view" if drive_id else None
            self.db.insert_file(
                id=child_id,
                filename=safe_filename(name or "document.pdf"),
                size_bytes=0,
                status="downloading",
                progress=5,
                detail=f"Downloading {index} of {len(remotes)}",
                source=provider,
                source_url=source_url,
                group_id=(row["group_id"] if "group_id" in row.keys() and row["group_id"] else "other"),
                owner_id=(row["owner_id"] if "owner_id" in row.keys() else None),
            )
            path = self._path(child_id)
            try:
                if provider == "gdrive":
                    size, fetched = download_gdrive_file(
                        drive_id or "",
                        path,
                        self.settings.max_upload_bytes,
                        session=session,
                        resourcekey=share.resourcekey,
                    )
                else:
                    size, fetched = download_url_to(
                        download or "",
                        path,
                        self.settings.max_upload_bytes,
                        session=session,
                    )
                digest = hash_file(path)
                existing = self.db.find_by_hash(digest, exclude_id=child_id)
                if existing is not None:
                    path.unlink(missing_ok=True)
                    self.db.delete_file(child_id)
                    continue
                self._ensure_quota(size, child_id)
                self.db.update_file(
                    child_id,
                    filename=safe_filename(name or fetched),
                    size_bytes=size,
                    sha256=digest,
                    status="queued",
                    progress=15,
                    detail="Queued",
                )
                index_pdf(
                    self.db,
                    self.settings,
                    child_id,
                    stop=lambda child_id=child_id: self.is_cancelled(file_id) or self.is_cancelled(child_id),
                )
                added += 1
            except (LinkError, ValueError) as exc:
                failed += 1
                path.unlink(missing_ok=True)
                if self.db.get_file(child_id):
                    self.db.update_file(
                        child_id,
                        status="error",
                        progress=0,
                        error=str(exc)[:500],
                        detail=None,
                        size_bytes=0,
                    )
            except Exception:
                failed += 1
                log.exception("folder file failed")
                path.unlink(missing_ok=True)
                if self.db.get_file(child_id):
                    self.db.update_file(
                        child_id,
                        status="error",
                        progress=0,
                        error="Could not read this PDF",
                        detail=None,
                        size_bytes=0,
                    )

        if added == 0 and failed == 0:
            raise LinkError("Those PDFs are already in the library.")
        # Children that failed stay in the library. The folder placeholder does not.
        self.db.delete_file(file_id)
