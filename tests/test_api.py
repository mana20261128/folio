from tests.conftest import upload, wait_ready
from tests.pdfgen import make_text_pdf


def test_health_reports_thai_and_english_ocr(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["ocr_ready"] is True
    assert "eng" in body["ocr_languages"]
    assert "tha" in body["ocr_languages"]
    assert body["persistence"] == "disabled"
    assert body["limits"]["max_upload_bytes"] == 50 * 1024 * 1024
    alias = client.get("/health")
    assert alias.status_code == 200
    assert alias.json() == body


def test_home_page_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Search every page." in response.text
    assert "/static/app.js" in response.text


def test_non_pdf_is_rejected(client):
    response = client.post(
        "/api/upload",
        files={"files": ("notes.pdf", b"this is not a pdf", "application/pdf")},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["added"] == []
    assert "not a PDF" in body["errors"][0]["error"]
    assert client.get("/api/files").json()["files"] == []


def test_oversize_upload_is_rejected(tiny_client):
    payload = b"%PDF-1.4\n" + (b"0" * 400)
    response = tiny_client.post(
        "/api/upload",
        files={"files": ("big.pdf", payload, "application/pdf")},
    )
    assert response.status_code == 400
    assert "larger than" in response.json()["errors"][0]["error"]
    assert tiny_client.get("/api/files").json()["files"] == []


def test_duplicate_upload_is_not_indexed_twice(client, tmp_path):
    path = tmp_path / "harbor.pdf"
    make_text_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    first = upload(client, path)
    assert wait_ready(client, first["id"])["status"] == "ready"
    second = upload(client, path)
    assert second["duplicate"] is True
    assert second["id"] == first["id"]
    files = client.get("/api/files").json()["files"]
    assert len(files) == 1


def test_bad_share_link_is_a_client_error(client):
    response = client.post("/api/links", json={"url": "https://evil.example/secret.pdf"})
    assert response.status_code == 400
    assert "Google Drive or OneDrive" in response.json()["detail"]
