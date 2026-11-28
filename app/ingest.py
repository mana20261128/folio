"""Extract a PDF's text layer, and OCR pages that are really pictures."""

from __future__ import annotations

import hashlib
import logging
import re
import subprocess
from pathlib import Path

import pypdfium2 as pdfium
import pytesseract
from PIL import Image, ImageOps
from pypdf import PdfReader

from app.config import Settings
from app.db import Database
from app.textutil import meaningful_count, normalize_text

log = logging.getLogger("folio.ingest")


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(5) == b"%PDF-"
    except OSError:
        return False


def tesseract_languages() -> list[str]:
    try:
        proc = subprocess.run(
            ["tesseract", "--list-langs"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    langs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of"):
            continue
        if " " in line or "/" in line:
            continue
        langs.append(line)
    return langs


def _close(obj: object) -> None:
    close = getattr(obj, "close", None)
    if callable(close):
        close()


def _render_page(document: pdfium.PdfDocument, index: int, scale: float) -> Image.Image:
    page = document[index]
    bitmap = None
    try:
        bitmap = page.render(scale=scale)
        return bitmap.to_pil()
    finally:
        if bitmap is not None:
            _close(bitmap)
        _close(page)


def detect_languages(text: str) -> str:
    thai = len(re.findall(r"[\u0E00-\u0E7F]", text or ""))
    latin = len(re.findall(r"[A-Za-z]", text or ""))
    if thai >= 8 and latin >= 8:
        return "both"
    if thai >= 8:
        return "th"
    if latin >= 8:
        return "en"
    return ""


def write_thumbnail(pdf_path: Path, dest: Path) -> None:
    """Small JPEG of page 1. Kept modest so a 512 MB host is not pressured."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    document = pdfium.PdfDocument(str(pdf_path))
    try:
        image = _render_page(document, 0, scale=1.0).convert("RGB")
        image.thumbnail((420, 640), Image.Resampling.LANCZOS)
        image.save(dest, "JPEG", quality=70, optimize=True)
    finally:
        _close(document)


def ocr_image(image: Image.Image) -> str:
    gray = ImageOps.autocontrast(image.convert("L"))
    config_block = "--oem 1 --psm 3"
    text = pytesseract.image_to_string(gray, lang="tha+eng", timeout=90, config=config_block)
    if meaningful_count(text) < 8:
        alt = pytesseract.image_to_string(gray, lang="tha+eng", timeout=90, config="--oem 1 --psm 6")
        if meaningful_count(alt) > meaningful_count(text):
            text = alt
    return text


def _ensure_ocr() -> None:
    langs = set(tesseract_languages())
    missing = [name for name in ("eng", "tha") if name not in langs]
    if missing:
        raise ValueError(
            "Scanned pages need Tesseract with English and Thai data "
            f"(missing: {', '.join(missing)})"
        )


def index_pdf(db: Database, settings: Settings, file_id: str, stop=None) -> None:
    def halted() -> bool:
        if stop is not None and stop():
            return True
        return db.get_file(file_id) is None

    if halted():
        return
    row = db.get_file(file_id)
    if row is None:
        return
    path = settings.pdf_dir / f"{file_id}.pdf"
    if not path.exists() or not is_pdf(path):
        raise ValueError("That file is not a PDF")

    if not halted():
        try:
            write_thumbnail(path, settings.thumbs_dir / f"{file_id}.jpg")
        except Exception:
            log.warning("thumbnail failed for %s", file_id, exc_info=True)

    digest = hash_file(path)
    existing = db.find_by_hash(digest, exclude_id=file_id)
    if existing is not None:
        path.unlink(missing_ok=True)
        db.update_file(file_id, size_bytes=0, sha256=digest)
        raise ValueError(f"This PDF is already in the library as {existing['filename']}")

    db.update_file(
        file_id,
        sha256=digest,
        size_bytes=path.stat().st_size,
        status="extracting",
        progress=6,
        detail="Reading text",
        error=None,
    )

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            unlocked = reader.decrypt("")
        except Exception as exc:
            raise ValueError("This PDF is password-protected") from exc
        if not unlocked:
            raise ValueError("This PDF is password-protected")

    count = len(reader.pages)
    if count == 0:
        raise ValueError("This PDF has no pages")
    if count > settings.max_pages:
        raise ValueError(f"This PDF has {count} pages. The limit is {settings.max_pages}.")

    db.update_file(file_id, page_count=count)
    pages: list[tuple[int, str, str]] = []
    warnings: list[int] = []
    document = None
    ocr_ready = False
    try:
        for index in range(count):
            if halted():
                return
            try:
                raw = reader.pages[index].extract_text() or ""
            except Exception:
                log.warning("text extract failed for %s page %s", file_id, index + 1, exc_info=True)
                raw = ""
            text = normalize_text(raw)[:100_000]
            if meaningful_count(text) >= settings.min_text_chars:
                method = "text"
            else:
                if not ocr_ready:
                    _ensure_ocr()
                    ocr_ready = True
                    document = pdfium.PdfDocument(str(path))
                progress = 8 + int(80 * index / count)
                db.update_file(
                    file_id,
                    status="ocr",
                    progress=progress,
                    detail=f"OCR page {index + 1} of {count}",
                )
                try:
                    image = _render_page(document, index, settings.ocr_scale)
                    text = normalize_text(ocr_image(image))[:100_000]
                except Exception as exc:
                    log.warning("ocr failed for %s page %s: %s", file_id, index + 1, exc)
                    warnings.append(index + 1)
                    text = ""
                method = "ocr"
            pages.append((index + 1, method, text))
            db.update_file(file_id, progress=8 + int(84 * (index + 1) / count))
    finally:
        if document is not None:
            _close(document)

    if halted():
        log.info("stopped indexing %s before publish", file_id)
        return
    db.update_file(file_id, status="indexing", progress=96, detail="Indexing")
    if not db.replace_pages(file_id, pages):
        log.info("skipped publish for deleted file %s", file_id)
        return
    ocr_pages = sum(1 for _, method, _ in pages if method == "ocr")
    detail = f"{count} page{'s' if count != 1 else ''} indexed"
    if ocr_pages:
        detail += f" · {ocr_pages} scanned"
    if warnings:
        detail += f" · could not read page {', '.join(str(n) for n in warnings[:6])}"
    try:
        from app.covers import store_cover

        store_cover(
            path,
            settings.thumbs_dir / f"{file_id}.jpg",
            row["filename"],
            [text for _, _, text in pages],
        )
    except Exception:
        log.warning("cover failed for %s", file_id, exc_info=True)
    db.update_file(
        file_id,
        status="ready",
        progress=100,
        detail=detail,
        error=None,
        page_count=count,
        languages=detect_languages(" ".join(text for _, _, text in pages)),
    )
    log.info("indexed %s (%s)", row["filename"], detail)
