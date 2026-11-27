from pypdf import PdfReader

from tests.conftest import search, upload, wait_ready
from tests.pdfgen import make_scan_pdf


def _assert_no_text_layer(path):
    reader = PdfReader(str(path))
    text = "".join((page.extract_text() or "") for page in reader.pages)
    assert text.strip() == "", text


def test_scanned_english_pdf_is_found_by_ocr(client, tmp_path):
    path = tmp_path / "harbor-scan.pdf"
    make_scan_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    _assert_no_text_layer(path)
    added = upload(client, path)
    ready = wait_ready(client, added["id"], timeout=90)
    assert ready["status"] == "ready", ready
    assert ready["pages"][0]["method"] == "ocr"
    preview = ready["pages"][0]["preview"]
    assert "lighthouse" in preview.lower(), preview
    found = search(client, "lighthouse")
    assert found["total"] == 1
    hit = found["results"][0]
    assert hit["filename"] == "harbor-scan.pdf"
    assert hit["page"] == 1
    assert hit["method"] == "ocr"
    assert "<mark>lighthouse</mark>" in hit["snippet"]
    assert search(client, "quiet harbor")["total"] == 1


def test_scanned_thai_pdf_is_found_by_substring(client, tmp_path):
    path = tmp_path / "thai-weather.pdf"
    make_scan_pdf(path, ["สวัสดีประเทศไทยอากาศอบอุ่น"])
    _assert_no_text_layer(path)
    added = upload(client, path)
    ready = wait_ready(client, added["id"], timeout=90)
    assert ready["status"] == "ready", ready
    assert ready["pages"][0]["method"] == "ocr"
    preview = ready["pages"][0]["preview"]
    assert "ประเทศไทย" in preview, preview
    assert "อากาศอบอุ่น" in preview, preview
    found = search(client, "อากาศอบอุ่น")
    assert found["total"] == 1, preview
    hit = found["results"][0]
    assert hit["method"] == "ocr"
    assert hit["page"] == 1
    assert "<mark>อากาศอบอุ่น</mark>" in hit["snippet"]
    # The query sits in the middle of the line, with no spaces on either side.
    middle = search(client, "เทศไทย")
    assert middle["total"] == 1, preview
    assert "<mark>เทศไทย</mark>" in middle["results"][0]["snippet"]
