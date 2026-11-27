"""Build tiny text-layer and image-only PDFs for tests."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

LATIN = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
THAI = "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf"
_THAI = re.compile(r"[\u0E00-\u0E7F]")


def _font_for(text: str) -> str:
    return THAI if _THAI.search(text) else LATIN


def _register() -> None:
    names = set(pdfmetrics.getRegisteredFontNames())
    if "FolioLatin" not in names:
        pdfmetrics.registerFont(TTFont("FolioLatin", LATIN))
    if "FolioThai" not in names:
        pdfmetrics.registerFont(TTFont("FolioThai", THAI))


def _runs(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    current = ""
    current_font = ""
    for char in text:
        font = "FolioThai" if _THAI.match(char) else "FolioLatin"
        if font != current_font and current:
            runs.append((current, current_font))
            current = ""
        current_font = font
        current += char
    if current:
        runs.append((current, current_font))
    return runs


def make_text_pdf(path: Path, pages: list[str]) -> None:
    _register()
    writer = canvas.Canvas(str(path), pagesize=letter)
    for page in pages:
        y = 740
        for line in page.split("\n"):
            x = 72
            for run, font in _runs(line):
                writer.setFont(font, 16)
                writer.drawString(x, y, run)
                x += writer.stringWidth(run, font, 16)
            y -= 28
        writer.showPage()
    writer.save()


def make_scan_pdf(path: Path, pages: list[str]) -> None:
    """Image-only PDF. There is no text layer, so search depends on OCR.

    The canvas is the size that stays legible after PDF rendering: a wide page
    with a deep margin. Tighter crops make Tesseract drop Thai vowels.
    """
    images = []
    for page in pages:
        lines = page.split("\n") or [""]
        image = Image.new("RGB", (2200, 500 + 140 * (len(lines) - 1)), "white")
        draw = ImageDraw.Draw(image)
        y = 180
        for line in lines:
            x = 80
            for run, font_path in _image_runs(line):
                font = ImageFont.truetype(font_path, 72)
                draw.text((x, y), run, fill="black", font=font)
                x += draw.textlength(run, font=font)
            y += 140
        images.append(image)
    first, *rest = images
    if rest:
        first.save(path, "PDF", resolution=200, save_all=True, append_images=rest)
    else:
        first.save(path, "PDF", resolution=200)


def _image_runs(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    current = ""
    current_path = ""
    for char in text:
        path = _font_for(char)
        if path != current_path and current:
            runs.append((current, current_path))
            current = ""
        current_path = path
        current += char
    if current:
        runs.append((current, current_path))
    return runs
