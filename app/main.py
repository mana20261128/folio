"""Folio web app: one shared PDF library and instant page search."""

from __future__ import annotations

import atexit
import logging
import re
import shutil
import signal
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import __version__
from app.config import Settings
from app.db import Database
from app.identity import CSRF_COOKIE, mount_identity
from app.ingest import hash_file, is_pdf, tesseract_languages
from app.jobs import JobRunner
from app.mailer import Mailer
from app.links import LinkError, parse_share_link
from app.search import search_library
from app.status import summarize
from app.sync import DatasetSync
from app.textutil import safe_filename

log = logging.getLogger("folio")
_SHUTDOWN_SYNCERS: list[DatasetSync] = []
_ATEXIT_ARMED = False


def _flush_all() -> None:
    for syncer in list(_SHUTDOWN_SYNCERS):
        try:
            syncer.flush()
        except Exception:
            log.warning("Dataset flush on shutdown failed", exc_info=True)


def _install_shutdown_flush(syncer: DatasetSync) -> None:
    """Flush a waiting dataset push when the process is asked to stop."""
    global _ATEXIT_ARMED
    if syncer not in _SHUTDOWN_SYNCERS:
        _SHUTDOWN_SYNCERS.append(syncer)
    if not _ATEXIT_ARMED:
        atexit.register(_flush_all)
        _ATEXIT_ARMED = True
    try:
        previous = signal.getsignal(signal.SIGTERM)
    except ValueError:
        return
    if getattr(previous, "_folio_flush", False):
        return

    def handler(signum, frame, previous=previous):
        _flush_all()
        if callable(previous) and previous not in (signal.SIG_DFL, signal.SIG_IGN):
            previous(signum, frame)

    handler._folio_flush = True  # type: ignore[attr-defined]
    try:
        signal.signal(signal.SIGTERM, handler)
    except ValueError:
        return
STATIC = Path(__file__).resolve().parent.parent / "static"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
_ID = re.compile(r"^[a-f0-9]{32}$")


def _check_id(file_id: str) -> str:
    if not _ID.fullmatch(file_id or ""):
        raise HTTPException(404, "File not found")
    return file_id


def _message(exc: HTTPException) -> str:
    detail = exc.detail
    return detail if isinstance(detail, str) else "Could not add that file"


def public_file(row) -> dict:
    keys = set(row.keys())
    return {
        "id": row["id"],
        "filename": row["filename"],
        "size_bytes": int(row["size_bytes"] or 0),
        "page_count": int(row["page_count"] or 0),
        "status": row["status"],
        "progress": int(row["progress"] or 0),
        "detail": row["detail"],
        "error": row["error"],
        "source": row["source"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"] if "updated_at" in keys else "",
        "sha256": row["sha256"],
        "text_pages": int(row["text_pages"]) if "text_pages" in keys else 0,
        "ocr_pages": int(row["ocr_pages"]) if "ocr_pages" in keys else 0,
        "duplicate": False,
        "languages": row["languages"] if "languages" in keys and row["languages"] else "",
    }


class LinkIn(BaseModel):
    url: str


class BulkDeleteIn(BaseModel):
    ids: list[str] | None = None
    all: bool = False
    filename: str | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.db_path)
    syncer = DatasetSync(settings, db)
    jobs = JobRunner(db, settings, syncer)
    mailer = Mailer(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.pdf_dir.mkdir(parents=True, exist_ok=True)
        settings.thumbs_dir.mkdir(parents=True, exist_ok=True)
        settings.page_cache_dir.mkdir(parents=True, exist_ok=True)
        syncer.restore()
        db.open()
        db.init()
        jobs.recover()
        jobs.backfill_covers()
        jobs.start()
        log.info("Folio ready, data in %s", settings.data_dir)
        _install_shutdown_flush(syncer)
        yield
        syncer.flush()
        jobs.stop()
        if not jobs.alive:
            db.close()

    app = FastAPI(title="Folio", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.jobs = jobs
    app.state.syncer = syncer
    app.state.mailer = mailer
    mount_identity(app, settings, db, mailer)

    @app.middleware("http")
    async def csrf_guard(request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            cookie = request.cookies.get(CSRF_COOKIE)
            header = request.headers.get("x-csrf-token")
            if not cookie or not header or header != cookie:
                return JSONResponse({"detail": "Refresh the page and try again"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "font-src 'self'; script-src 'self'; frame-src 'self'; "
            "object-src 'self'; base-uri 'self'; form-action 'self'"
        )
        return response

    @app.get("/api/health")
    @app.get("/health")
    def health():
        langs = tesseract_languages()
        return {
            "ok": True,
            "version": __version__,
            "ocr_languages": langs,
            "ocr_ready": "eng" in langs and "tha" in langs,
            "persistence": "enabled" if syncer.enabled else "disabled",
            "sync_error": syncer.last_error,
            "limits": {
                "max_upload_bytes": settings.max_upload_bytes,
                "max_total_bytes": settings.max_total_bytes,
                "max_pages": settings.max_pages,
                "max_files": settings.max_files,
                "max_folder_files": settings.max_folder_files,
            },
        }

    @app.get("/api/files")
    def list_files(request: Request):
        user = app.state.session_user(request)
        rows = db.list_files()
        return {"files": [present(row, user) for row in rows], "summary": summarize(rows)}

    @app.get("/api/files/{file_id}")
    def file_detail(file_id: str, request: Request):
        _check_id(file_id)
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "File not found")
        user = app.state.session_user(request)
        pages = db.page_summaries(file_id)
        payload = present(row, user)
        payload["pages"] = [
            {
                "page": item["page_num"],
                "method": item["method"],
                "chars": item["chars"],
                "preview": item["preview"],
            }
            for item in pages
        ]
        payload["text_pages"] = sum(1 for item in pages if item["method"] == "text")
        payload["ocr_pages"] = sum(1 for item in pages if item["method"] == "ocr")
        return payload

    @app.get("/api/files/{file_id}/thumb")
    def file_thumb(file_id: str):
        _check_id(file_id)
        path = settings.thumbs_dir / f"{file_id}.jpg"
        if not path.is_file():
            raise HTTPException(404, "File not found")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/files/{file_id}/pages/{page_num}")
    def file_page(file_id: str, page_num: int):
        _check_id(file_id)
        row = db.get_file(file_id)
        pdf_path = settings.pdf_dir / f"{file_id}.pdf"
        total = int(row["page_count"] or 0) if row is not None else 0
        if row is None or not pdf_path.is_file() or page_num < 1 or (total and page_num > total):
            raise HTTPException(404, "File not found")
        dest = settings.page_cache_dir / file_id / f"{page_num}.webp"
        try:
            from app.pages import cached_page_image

            cached_page_image(pdf_path, page_num, dest)
        except Exception as exc:
            log.warning("page render failed for %s p%s: %s", file_id, page_num, exc)
            raise HTTPException(404, "File not found") from exc
        if not dest.is_file():
            raise HTTPException(404, "File not found")
        return FileResponse(dest, media_type="image/webp", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/files/{file_id}/pdf")
    def file_pdf(file_id: str):
        _check_id(file_id)
        row = db.get_file(file_id)
        path = settings.pdf_dir / f"{file_id}.pdf"
        if row is None or not path.exists():
            raise HTTPException(404, "File not found")
        return FileResponse(
            path,
            media_type="application/pdf",
            filename=row["filename"],
            content_disposition_type="inline",
        )

    def present(row, user=None) -> dict:
        data = public_file(row)
        keys = set(row.keys())
        data["thumb"] = (settings.thumbs_dir / f"{row['id']}.jpg").is_file()
        data["group_id"] = row["group_id"] if "group_id" in keys and row["group_id"] else "other"
        data["owner_id"] = row["owner_id"] if "owner_id" in keys else None
        data["can_delete"] = bool(user and app.state.can_delete(user, row))
        data["view_count"] = int(row["view_count"]) if "view_count" in keys and row["view_count"] is not None else 0
        return data

    def unlink_stored_pdf(file_id: str) -> None:
        path = settings.pdf_dir / f"{file_id}.pdf"
        path.unlink(missing_ok=True)
        path.with_suffix(".pdf.part").unlink(missing_ok=True)
        (settings.thumbs_dir / f"{file_id}.jpg").unlink(missing_ok=True)
        shutil.rmtree(settings.page_cache_dir / file_id, ignore_errors=True)

    def remove_ids(file_ids: list[str], user) -> dict:
        """Drop files, their pages, and the PDFs. Schedules one sync for the batch."""
        deleted: list[dict] = []
        missing: list[str] = []
        seen: set[str] = set()
        real_ids: list[str] = []
        for file_id in file_ids:
            if file_id in seen:
                continue
            seen.add(file_id)
            if not _ID.fullmatch(file_id or ""):
                missing.append(file_id)
                continue
            real_ids.append(file_id)
        if real_ids:
            jobs.cancel(real_ids)
        for file_id in real_ids:
            row = db.get_file(file_id)
            if row is None:
                missing.append(file_id)
                continue
            if not app.state.can_delete(user, row):
                raise HTTPException(403, "You can only delete your own files")
            db.delete_file(file_id)
            unlink_stored_pdf(file_id)
            deleted.append({"id": file_id, "filename": row["filename"]})
        if deleted:
            syncer.schedule()
        return {"deleted": deleted, "missing": missing}

    @app.post("/api/files/delete")
    def bulk_delete(body: BulkDeleteIn, request: Request):
        actor = app.state.session_user(request)
        if actor is None:
            raise HTTPException(401, "Sign in to continue")
        if body.ids is not None:
            if len(body.ids) > 500:
                raise HTTPException(400, "Delete fewer files at a time")
            return remove_ids(body.ids, actor)
        if body.all:
            return remove_ids([row["id"] for row in db.list_files()], actor)
        needle = (body.filename or "").strip().lower()
        if needle:
            matched = [
                row["id"]
                for row in db.list_files()
                if needle in (row["filename"] or "").lower()
            ]
            return remove_ids(matched, actor)
        raise HTTPException(400, "Choose files to delete")

    @app.post("/api/files/{file_id}/retry")
    def retry_file(file_id: str, request: Request):
        _check_id(file_id)
        actor = app.state.session_user(request)
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "File not found")
        if actor is None or (actor["role"] != "admin" and row["owner_id"] != actor["id"]):
            raise HTTPException(403, "You can only delete your own files")
        if row["status"] != "error":
            raise HTTPException(409, "Only a failed file can be retried")
        path = settings.pdf_dir / f"{file_id}.pdf"
        if path.exists():
            status, detail = "queued", "Queued"
        elif row["source_url"]:
            status, detail = "downloading", "Downloading"
        else:
            raise HTTPException(400, "The PDF is gone. Add it again.")
        db.update_file(file_id, status=status, progress=2, detail=detail, error=None)
        jobs.enqueue(file_id)
        return present(db.get_file(file_id), actor)

    @app.delete("/api/files/{file_id}")
    def remove_file(file_id: str, request: Request):
        _check_id(file_id)
        actor = app.state.session_user(request)
        if actor is None:
            raise HTTPException(401, "Sign in to continue")
        result = remove_ids([file_id], actor)
        if not result["deleted"]:
            raise HTTPException(404, "File not found")
        return Response(status_code=204)

    @app.get("/api/search")
    def search(q: str = "", limit: int = 20):
        try:
            return search_library(db, q, limit)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    async def accept_upload(upload: UploadFile, user, group_id: str | None = None) -> dict:
        if db.count_active() >= settings.max_files:
            raise HTTPException(
                413,
                f"The library already has {settings.max_files} files. Delete one and try again.",
            )
        file_id = uuid.uuid4().hex
        path = settings.pdf_dir / f"{file_id}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        if settings.max_upload_bytes % (1024 * 1024) == 0:
            limit_label = f"{settings.max_upload_bytes // (1024 * 1024)} MB"
        else:
            limit_label = f"{settings.max_upload_bytes} bytes"
        try:
            with path.open("wb") as handle:
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > settings.max_upload_bytes:
                        raise HTTPException(
                            413,
                            f"{upload.filename or 'File'} is larger than the {limit_label} limit",
                        )
                    handle.write(chunk)
            if size < 5 or not is_pdf(path):
                raise HTTPException(400, f"{upload.filename or 'File'} is not a PDF")
            digest = hash_file(path)
            existing = db.find_by_hash(digest)
            if existing is not None:
                path.unlink(missing_ok=True)
                payload = present(existing)
                payload["duplicate"] = True
                return payload
            if db.total_bytes() + size > settings.max_total_bytes:
                raise HTTPException(413, "The library is full. Delete a file and try again.")
            chosen = group_id or "other"
            if db.get_group(chosen) is None:
                raise HTTPException(400, "Choose a group")
            db.insert_file(
                id=file_id,
                filename=safe_filename(upload.filename or "document.pdf"),
                size_bytes=size,
                sha256=digest,
                status="queued",
                progress=4,
                detail="Queued",
                source="upload",
                group_id=chosen,
                owner_id=user["id"],
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        jobs.enqueue(file_id)
        saved = db.get_file(file_id)
        return present(saved, user)

    @app.post("/api/upload")
    async def upload(request: Request, files: list[UploadFile] = File(...), group_id: str | None = None):
        user = app.state.require_verified(request)
        if not files:
            raise HTTPException(400, "Choose a PDF to add")
        added = []
        errors = []
        for item in files:
            try:
                added.append(await accept_upload(item, user, group_id))
            except HTTPException as exc:
                errors.append({"filename": item.filename or "file", "error": _message(exc)})
        return JSONResponse(
            status_code=200 if added else 400,
            content={"added": added, "errors": errors},
        )

    @app.post("/api/links")
    def add_link(body: LinkIn, request: Request):
        user = app.state.require_verified(request)
        try:
            share = parse_share_link(body.url)
        except LinkError as exc:
            raise HTTPException(400, str(exc)) from exc
        if db.count_active() >= settings.max_files:
            raise HTTPException(413, "The library is full. Delete a file and try again.")
        file_id = uuid.uuid4().hex
        db.insert_file(
            id=file_id,
            filename=share.placeholder_name,
            size_bytes=0,
            status="downloading",
            progress=2,
            detail="Listing shared folder" if share.kind == "folder" else "Downloading",
            source=share.source_name,
            source_url=share.original_url,
            group_id="other",
            owner_id=user["id"],
        )
        jobs.enqueue(file_id)
        return {"added": [present(db.get_file(file_id), user)], "errors": []}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
