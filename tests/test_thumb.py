from tests.conftest import upload, wait_ready
from tests.pdfgen import make_text_pdf


def test_ingest_writes_a_small_jpeg_cover_and_delete_removes_it(client, tmp_path):
    path = tmp_path / "cover.pdf"
    make_text_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."])
    added = upload(client, path)
    ready = wait_ready(client, added["id"])
    assert ready["status"] == "ready", ready
    assert ready["thumb"] is True
    assert ready["languages"] == "en"

    thumb = client.get(f"/api/files/{added['id']}/thumb")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"].startswith("image/jpeg")
    assert thumb.content[:2] == b"\xff\xd8"
    assert 800 < len(thumb.content) < 180_000

    assert client.delete(f"/api/files/{added['id']}").status_code == 204
    assert client.get(f"/api/files/{added['id']}/thumb").status_code == 404
    assert not (client.app.state.settings.thumbs_dir / f"{added['id']}.jpg").exists()
