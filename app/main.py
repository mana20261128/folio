"""Folio web app: one shared PDF library and instant page search."""

from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import __version__
from app.config import Settings
from app.db import Database
from app.ingest import hash_file, is_pdf, tesseract_languages
from app.jobs import JobRunner
from app.links import LinkError, parse_share_link
from app.search import search_library
from app.sync import DatasetSync
from app.textutil import safe_filename

log = logging.getLogger("folio")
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
        "sha256": row["sha256"],
        "text_pages": int(row["text_pages"]) if "text_pages" in keys else 0,
        "ocr_pages": int(row["ocr_pages"]) if "ocr_pages" in keys else 0,
        "duplicate": False,
    }


class LinkIn(BaseModel):
    url: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.db_path)
    syncer = DatasetSync(settings, db)
    jobs = JobRunner(db, settings, syncer)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.pdf_dir.mkdir(parents=True, exist_ok=True)
        syncer.restore()
        db.open()
        db.init()
        jobs.recover()
        jobs.start()
        log.info("Folio ready, data in %s", settings.data_dir)
        yield
        jobs.stop()
        if not jobs.alive:
            db.close()

    app = FastAPI(title="Folio", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.jobs = jobs
    app.state.syncer = syncer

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
    def list_files():
        return {"files": [public_file(row) for row in db.list_files()]}

    @app.get("/api/files/{file_id}")
    def file_detail(file_id: str):
        _check_id(file_id)
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "File not found")
        pages = db.page_summaries(file_id)
        payload = public_file(row)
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

    @app.delete("/api/files/{file_id}")
    def remove_file(file_id: str):
        _check_id(file_id)
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "File not found")
        db.delete_file(file_id)
        (settings.pdf_dir / f"{file_id}.pdf").unlink(missing_ok=True)
        syncer.schedule()
        return Response(status_code=204)

    @app.get("/api/search")
    def search(q: str = "", limit: int = 20):
        try:
            return search_library(db, q, limit)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    async def accept_upload(upload: UploadFile) -> dict:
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
                payload = public_file(existing)
                payload["duplicate"] = True
                return payload
            if db.total_bytes() + size > settings.max_total_bytes:
                raise HTTPException(413, "The library is full. Delete a file and try again.")
            db.insert_file(
                id=file_id,
                filename=safe_filename(upload.filename or "document.pdf"),
                size_bytes=size,
                sha256=digest,
                status="queued",
                progress=4,
                detail="Queued",
                source="upload",
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        jobs.enqueue(file_id)
        saved = db.get_file(file_id)
        return public_file(saved)

    @app.post("/api/upload")
    async def upload(files: list[UploadFile] = File(...)):
        if not files:
            raise HTTPException(400, "Choose a PDF to add")
        added = []
        errors = []
        for item in files:
            try:
                added.append(await accept_upload(item))
            except HTTPException as exc:
                errors.append({"filename": item.filename or "file", "error": _message(exc)})
        return JSONResponse(
            status_code=200 if added else 400,
            content={"added": added, "errors": errors},
        )

    @app.post("/api/links")
    def add_link(body: LinkIn):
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
        )
        jobs.enqueue(file_id)
        return {"added": [public_file(db.get_file(file_id))], "errors": []}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
