"""Render one PDF page to a cached WebP. One render at a time, so a small host stays within memory."""

from __future__ import annotations

import threading
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

_LOCK = threading.Lock()


def _close(obj: object) -> None:
    close = getattr(obj, "close", None)
    if callable(close):
        close()


def write_page_image(pdf_path: Path, page_number: int, dest: Path) -> None:
    """Write a single page as WebP. page_number is 1-based."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(".part")
    document = pdfium.PdfDocument(str(pdf_path))
    page = None
    bitmap = None
    try:
        if page_number < 1 or page_number > len(document):
            raise ValueError("page out of range")
        page = document[page_number - 1]
        width = float(page.get_width() or 612)
        scale = min(1.6, 1000 / max(width, 1.0))
        bitmap = page.render(scale=scale)
        image = bitmap.to_pil().convert("RGB")
        image.thumbnail((1000, 1400), Image.Resampling.LANCZOS)
        image.save(partial, "WEBP", quality=68, method=2)
        partial.replace(dest)
    finally:
        if bitmap is not None:
            _close(bitmap)
        if page is not None:
            _close(page)
        _close(document)
        partial.unlink(missing_ok=True)


def cached_page_image(pdf_path: Path, page_number: int, dest: Path) -> Path:
    if dest.is_file():
        return dest
    with _LOCK:
        if not dest.is_file():
            write_page_image(pdf_path, page_number, dest)
    return dest
