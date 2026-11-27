from pypdf import PdfReader, PdfWriter

from tests.conftest import search, upload, wait_ready
from tests.pdfgen import make_text_pdf


def test_english_ranking_snippets_and_word_boundaries(client, tmp_path):
    harbor = tmp_path / "harbor-log.pdf"
    garden = tmp_path / "garden-notes.pdf"
    single = tmp_path / "single-mention.pdf"
    named = tmp_path / "lighthouse-inventory.pdf"
    make_text_pdf(harbor, ["lighthouse lighthouse lighthouse on the stone pier."])
    make_text_pdf(garden, ["Basil and tomatoes fill the garden beds beside the wall."])
    make_text_pdf(single, ["A lighthouse stands far from the road."])
    make_text_pdf(named, ["Spare bulbs and paint cans in the shed."])
    for path in (harbor, garden, single, named):
        added = upload(client, path)
        ready = wait_ready(client, added["id"])
        assert ready["status"] == "ready", ready
        assert ready["text_pages"] == 1
        assert ready["ocr_pages"] == 0

    found = search(client, "lighthouse")
    names = [hit["filename"] for hit in found["results"]]
    assert names == ["harbor-log.pdf", "single-mention.pdf", "lighthouse-inventory.pdf"]
    assert found["results"][0]["score"] > found["results"][1]["score"] > found["results"][2]["score"]
    top = found["results"][0]
    assert top["page"] == 1
    assert "<mark>lighthouse</mark>" in top["snippet"]
    assert "stone" in top["snippet"]
    assert top["snippet"].count("<mark>") == top["snippet"].count("</mark>")
    assert found["results"][2]["method"] == "filename"
    assert "<mark>lighthouse</mark>" in found["results"][2]["snippet"]

    assert search(client, "LIGHTHOUSE")["total"] == 3
    assert search(client, "house")["total"] == 0
    assert search(client, "garden")["results"][0]["filename"] == "garden-notes.pdf"


def test_phrase_match_requires_every_term(client, tmp_path):
    path = tmp_path / "harbor.pdf"
    make_text_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    added = upload(client, path)
    assert wait_ready(client, added["id"])["status"] == "ready"
    both = search(client, "quiet harbor")
    assert both["total"] == 1
    assert "<mark>quiet</mark>" in both["results"][0]["snippet"]
    assert "<mark>harbor</mark>" in both["results"][0]["snippet"]
    assert search(client, "quiet tomato")["total"] == 0


def test_match_is_the_right_page(client, tmp_path):
    path = tmp_path / "field-notes.pdf"
    make_text_pdf(
        path,
        [
            "Tomato vines and basil fill the garden beds.",
            "The lighthouse log records the evening tide.",
        ],
    )
    added = upload(client, path)
    ready = wait_ready(client, added["id"])
    assert ready["status"] == "ready"
    assert ready["page_count"] == 2
    found = search(client, "lighthouse")
    assert [(hit["filename"], hit["page"]) for hit in found["results"]] == [("field-notes.pdf", 2)]


def test_thai_substring_search_without_spaces(client, tmp_path):
    """Thai words are not separated by spaces, so a piece from the middle must match."""
    path = tmp_path / "bangkok-report.pdf"
    make_text_pdf(
        path,
        ["รายงานประจำปีของกรุงเทพมหานครเรื่องการขนส่งสาธารณะ\nฤดูฝนเริ่มต้นในเดือนพฤษภาคม"],
    )
    added = upload(client, path)
    ready = wait_ready(client, added["id"])
    assert ready["status"] == "ready", ready
    assert ready["pages"][0]["method"] == "text"

    middle = search(client, "เทพมหา")
    assert middle["total"] == 1
    assert middle["results"][0]["filename"] == "bangkok-report.pdf"
    snippet = middle["results"][0]["snippet"]
    assert "<mark>เทพมหา</mark>" in snippet
    plain = snippet.replace("<mark>", "").replace("</mark>", "")
    assert "กรุงเทพมหานคร" in plain

    compound = search(client, "ขนส่งสาธารณะ")
    assert compound["total"] == 1
    assert "<mark>ขนส่งสาธารณะ</mark>" in compound["results"][0]["snippet"]

    # Two characters are below the trigram width, so this uses the direct scan.
    short = search(client, "ฝน")
    assert short["total"] == 1
    assert "<mark>ฝน</mark>" in short["results"][0]["snippet"]

    assert search(client, "เชียงใหม่")["total"] == 0


def test_snippet_escapes_html(client, tmp_path):
    path = tmp_path / "pier-notes.pdf"
    make_text_pdf(path, ["The lighthouse <script>alert(1)</script> stands by the pier."])
    added = upload(client, path)
    assert wait_ready(client, added["id"])["status"] == "ready"
    snippet = search(client, "lighthouse")["results"][0]["snippet"]
    assert "<mark>lighthouse</mark>" in snippet
    assert "<script" not in snippet
    assert "&lt;script&gt;" in snippet


def test_password_protected_pdf_is_rejected(client, tmp_path):
    plain = tmp_path / "plain.pdf"
    locked = tmp_path / "locked.pdf"
    make_text_pdf(plain, ["The lighthouse key is not in this copy."])
    reader = PdfReader(str(plain))
    writer = PdfWriter()
    writer.append(reader)
    writer.encrypt("secret")
    with locked.open("wb") as handle:
        writer.write(handle)
    added = upload(client, locked)
    ready = wait_ready(client, added["id"])
    assert ready["status"] == "error"
    assert "password" in (ready["error"] or "").lower()


def test_delete_removes_the_file_from_search(client, tmp_path):
    path = tmp_path / "harbor.pdf"
    make_text_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    added = upload(client, path)
    assert wait_ready(client, added["id"])["status"] == "ready"
    pdf = client.get(f"/api/files/{added['id']}/pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF-")
    assert search(client, "scarlet")["total"] == 1
    deleted = client.delete(f"/api/files/{added['id']}")
    assert deleted.status_code == 204
    assert client.get(f"/api/files/{added['id']}").status_code == 404
    assert search(client, "scarlet")["total"] == 0


def test_short_query_is_rejected(client):
    response = client.get("/api/search", params={"q": "a"})
    assert response.status_code == 400
