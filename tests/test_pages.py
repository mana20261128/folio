"""Server-rendered page images stand in for a phone PDF plugin."""

from tests.conftest import upload, wait_ready
from tests.pdfgen import make_text_pdf


def test_page_image_is_webp_cached_and_removed_with_the_file(client, tmp_path):
    path = tmp_path / "notes.pdf"
    make_text_pdf(path, [
        "The scarlet lighthouse stands above the quiet harbor.",
        "Second page of the harbor log, with boats between the piers.",
    ])
    added = upload(client, path)
    ready = wait_ready(client, added["id"])
    assert ready["page_count"] == 2

    image = client.get(f"/api/files/{added['id']}/pages/1")
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/webp")
    assert image.content[8:12] == b"WEBP"
    assert len(image.content) > 500
    again = client.get(f"/api/files/{added['id']}/pages/1")
    assert again.content == image.content
    assert client.get(f"/api/files/{added['id']}/pages/9").status_code == 404

    cache = client.app.state.settings.page_cache_dir / added["id"]
    assert (cache / "1.webp").is_file()
    assert client.delete(f"/api/files/{added['id']}").status_code == 204
    assert not cache.exists()
