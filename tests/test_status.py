import time

from app.status import indexing_note

from tests.conftest import search, upload, wait_ready
from tests.pdfgen import make_scan_pdf, make_text_pdf


def test_indexing_note_wording():
    assert indexing_note(0) is None
    assert indexing_note(1) == "1 file is still being indexed and isn't searchable yet."
    assert indexing_note(3) == "3 files are still being indexed and aren't searchable yet."


def test_search_reports_files_that_are_not_searchable_yet(client, tmp_path):
    path = tmp_path / "ready.pdf"
    make_text_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    added = upload(client, path)
    assert wait_ready(client, added["id"])["status"] == "ready"
    client.app.state.db.insert_file(
        id="c" * 32,
        filename="still-scanning.pdf",
        size_bytes=10,
        status="ocr",
        progress=40,
        detail="OCR page 2 of 5",
        source="upload",
    )
    found = search(client, "lighthouse")
    assert found["indexing"] == 1
    assert found["note"] == "1 file is still being indexed and isn't searchable yet."
    assert found["total"] == 1
    summary = client.get("/api/files").json()["summary"]
    assert summary["ready"] == 1
    assert summary["indexing"] == 1
    assert summary["note"] == found["note"]
    listed = {item["filename"]: item for item in client.get("/api/files").json()["files"]}
    assert listed["still-scanning.pdf"]["status"] == "ocr"
    assert listed["still-scanning.pdf"]["detail"] == "OCR page 2 of 5"
    assert listed["ready.pdf"]["status"] == "ready"


def test_text_pdf_reaches_ready_and_scan_reports_each_page(client, tmp_path):
    text_path = tmp_path / "notes.pdf"
    make_text_pdf(text_path, ["A quiet garden beside the wall."])
    text_added = upload(client, text_path)
    text_ready = wait_ready(client, text_added["id"])
    assert text_ready["status"] == "ready"
    assert text_ready["progress"] == 100
    assert text_ready["pages"][0]["method"] == "text"

    scan_path = tmp_path / "scan.pdf"
    make_scan_pdf(
        scan_path,
        [
            "The scarlet lighthouse stands above the quiet harbor.",
            "Night boats follow the beam into the bay.",
            "The lens was cleaned before the tide.",
            "Stone piers hold the evening mark.",
        ],
    )
    started = time.perf_counter()
    scan_added = upload(client, scan_path)
    health = client.get("/api/health")
    searched = client.get("/api/search", params={"q": "lighthouse"})
    assert health.status_code == 200
    assert searched.status_code == 200
    assert time.perf_counter() - started < 2.0

    seen = set()
    details = []
    deadline = time.time() + 60
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/files/{scan_added['id']}").json()
        seen.add(last["status"])
        if last.get("detail"):
            details.append(last["detail"])
        if last["status"] in ("ready", "error"):
            break
        time.sleep(0.05)
    assert last["status"] == "ready", last
    assert "ocr" in seen
    assert any(detail.startswith("OCR page ") and " of 4" in detail for detail in details)
    assert [page["method"] for page in last["pages"]] == ["ocr", "ocr", "ocr", "ocr"]
    assert searched.json()["indexing"] >= 1 or "ready" in seen


def test_failed_file_can_be_retried(client, tmp_path):
    from pypdf import PdfReader, PdfWriter

    plain = tmp_path / "plain.pdf"
    locked = tmp_path / "locked.pdf"
    make_text_pdf(plain, ["A locked lighthouse note."])
    writer = PdfWriter()
    writer.append(PdfReader(str(plain)))
    writer.encrypt("secret")
    with locked.open("wb") as handle:
        writer.write(handle)
    added = upload(client, locked)
    failed = wait_ready(client, added["id"])
    assert failed["status"] == "error"
    assert "password" in (failed["error"] or "").lower()

    plain_added = upload(client, plain)
    ready = wait_ready(client, plain_added["id"])
    assert ready["status"] == "ready"
    assert client.post(f"/api/files/{ready['id']}/retry").status_code == 409

    retried = client.post(f"/api/files/{failed['id']}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"
    again = wait_ready(client, failed["id"])
    assert again["status"] == "error"
    assert again["error"]
