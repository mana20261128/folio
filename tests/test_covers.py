"""Generated covers for text-only PDFs, and real renders for designed pages."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.config import Settings
from app.covers import (
    cover_brief,
    is_text_only_first_page,
    refresh_stored_cover,
    render_cover_jpeg,
)
from app.db import Database
from app.jobs import JobRunner
from app.sync import DatasetSync
from tests.pdfgen import make_scan_pdf, make_text_pdf


def _color_cover(path: Path) -> None:
    image = Image.new("RGB", (640, 860), "#c45b4a")
    draw = ImageDraw.Draw(image)
    draw.ellipse((70, 120, 560, 620), fill="#f2d3a2")
    draw.rectangle((0, 700, 640, 860), fill="#7a2e28")
    image.save(path, "PDF", resolution=90)


def _ruled_page(path: Path) -> None:
    writer = canvas.Canvas(str(path), pagesize=letter)
    writer.setFillColorRGB(0.75, 0.2, 0.18)
    writer.rect(72, 740, 40, 40, fill=1, stroke=0)
    writer.setFillColorRGB(0, 0, 0)
    writer.setFont("Times-Roman", 16)
    writer.drawString(72, 700, "A short note with a red mark.")
    writer.save()


def test_text_page_and_text_scan_are_plain_but_color_and_drawing_are_not(tmp_path):
    text_pdf = tmp_path / "text.pdf"
    scan_pdf = tmp_path / "scan.pdf"
    color_pdf = tmp_path / "color.pdf"
    drawn_pdf = tmp_path / "drawn.pdf"
    make_text_pdf(text_pdf, ["The harbor log\nNight boats pass the stone piers."])
    make_scan_pdf(scan_pdf, ["กรุงเทพมหานครขยายเส้นทางรถไฟฟ้า"])
    _color_cover(color_pdf)
    _ruled_page(drawn_pdf)

    assert is_text_only_first_page(text_pdf) is True
    assert is_text_only_first_page(scan_pdf) is True
    assert is_text_only_first_page(color_pdf) is False
    assert is_text_only_first_page(drawn_pdf) is False


def test_cover_is_deterministic_and_depends_on_the_text():
    filename = "harbor-notes.pdf"
    pages = ["The scarlet lighthouse stands above the quiet harbor."]
    first = render_cover_jpeg(filename, pages)
    second = render_cover_jpeg(filename, pages)
    other = render_cover_jpeg("garden-notes.pdf", ["Basil and tomatoes fill the garden beds."])
    assert first == second
    assert first != other
    assert first[:2] == b"\xff\xd8"
    assert 5_000 < len(first) < 180_000


def test_thai_title_shapes_and_does_not_crash():
    assert features.check("raqm")
    font_path = Path(__file__).resolve().parents[1] / "app" / "fonts" / "NotoSansThai-Regular.ttf"
    font = ImageFont.truetype(str(font_path), 48, layout_engine=ImageFont.Layout.RAQM)
    probe = Image.new("RGB", (200, 80), "white")
    draw = ImageDraw.Draw(probe)
    assert draw.textlength("กิ", font=font) < draw.textlength("กก", font=font) * 0.8

    brief = cover_brief(
        "bangkok-notes.pdf",
        ["กรุงเทพมหานครขยายเส้นทางรถไฟฟ้าเพื่อลดความแออัดในช่วงเวลาเร่งด่วน"],
    )
    assert "รถไฟฟ้า" in brief.keywords
    jpeg = render_cover_jpeg(
        "bangkok-notes.pdf",
        ["กรุงเทพมหานครขยายเส้นทางรถไฟฟ้าเพื่อลดความแออัดในช่วงเวลาเร่งด่วน"],
    )
    image = Image.open(__import__("io").BytesIO(jpeg))
    assert image.size == (420, 560)
    colors = image.getcolors(maxcolors=200_000)
    assert colors is not None and len(colors) > 40


def test_backfill_replaces_a_text_placeholder_and_keeps_a_designed_page(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", hf_token="", dataset_repo="")
    settings.pdf_dir.mkdir(parents=True)
    settings.thumbs_dir.mkdir(parents=True)
    db = Database(settings.db_path)
    db.open()
    db.init()

    text_id = "a" * 32
    text_pdf = settings.pdf_dir / f"{text_id}.pdf"
    make_text_pdf(text_pdf, ["The finance office revised the annual budget and tax plan."])
    placeholder = settings.thumbs_dir / f"{text_id}.jpg"
    placeholder.write_bytes(b"plain-page-placeholder")
    db.insert_file(
        id=text_id,
        filename="budget.pdf",
        size_bytes=text_pdf.stat().st_size,
        sha256="1" * 64,
        page_count=1,
        status="ready",
        progress=100,
        detail="1 page indexed",
        error=None,
        source="upload",
        source_url=None,
        languages="en",
    )
    db.replace_pages(text_id, [(1, "text", "The finance office revised the annual budget and tax plan.")])

    color_id = "b" * 32
    color_pdf = settings.pdf_dir / f"{color_id}.pdf"
    _color_cover(color_pdf)
    kept = b"\xff\xd8designed-page-thumbnail"
    (settings.thumbs_dir / f"{color_id}.jpg").write_bytes(kept)
    db.insert_file(
        id=color_id,
        filename="poster.pdf",
        size_bytes=color_pdf.stat().st_size,
        sha256="2" * 64,
        page_count=1,
        status="ready",
        progress=100,
        detail="1 page indexed",
        error=None,
        source="upload",
        source_url=None,
        languages="en",
    )
    db.replace_pages(color_id, [(1, "text", "A designed poster.")])

    jobs = JobRunner(db, settings, DatasetSync(settings, db))
    jobs.backfill_covers()
    assert set(jobs._cover_queue) == {text_id, color_id}
    jobs._backfill_one()
    jobs._backfill_one()

    generated = placeholder.read_bytes()
    assert generated[:2] == b"\xff\xd8"
    assert generated != b"plain-page-placeholder"
    assert refresh_stored_cover(db, settings, text_id) is False
    assert (settings.thumbs_dir / f"{color_id}.jpg").read_bytes() == kept
    assert jobs.syncer.schedule_count == 1
    db.close()
