import time

from app.ingest import index_pdf

from tests.conftest import search, upload, wait_ready
from tests.pdfgen import make_scan_pdf, make_text_pdf


def _ready_pdf(client, tmp_path, name, text):
    path = tmp_path / name
    make_text_pdf(path, [text])
    added = upload(client, path)
    ready = wait_ready(client, added["id"])
    assert ready["status"] == "ready", ready
    return added


def test_single_delete_drops_the_search_hit_and_syncs_once(client, tmp_path):
    added = _ready_pdf(client, tmp_path, "harbor.pdf", "The scarlet lighthouse stands above the quiet harbor.")
    syncer = client.app.state.syncer
    before = syncer.schedule_count
    response = client.delete(f"/api/files/{added['id']}")
    assert response.status_code == 204
    assert syncer.schedule_count == before + 1
    assert client.get(f"/api/files/{added['id']}").status_code == 404
    assert not (client.app.state.settings.pdf_dir / f"{added['id']}.pdf").exists()
    assert search(client, "lighthouse")["total"] == 0


def test_bulk_delete_is_one_sync_and_keeps_the_rest(client, tmp_path):
    alpha = _ready_pdf(client, tmp_path, "alpha.pdf", "alpha lighthouse north")
    beta = _ready_pdf(client, tmp_path, "beta.pdf", "beta garden south")
    gamma = _ready_pdf(client, tmp_path, "gamma.pdf", "gamma lighthouse east")
    syncer = client.app.state.syncer
    before = syncer.schedule_count
    missing = "a" * 32
    response = client.post(
        "/api/files/delete",
        json={"ids": [alpha["id"], gamma["id"], alpha["id"], missing]},
    )
    assert response.status_code == 200
    body = response.json()
    assert {item["id"] for item in body["deleted"]} == {alpha["id"], gamma["id"]}
    assert missing in body["missing"]
    assert syncer.schedule_count == before + 1
    assert search(client, "lighthouse")["total"] == 0
    found = search(client, "garden")
    assert found["total"] == 1
    assert found["results"][0]["filename"] == "beta.pdf"
    assert client.get(f"/api/files/{beta['id']}").status_code == 200


def test_separate_deletes_schedule_once_each(client, tmp_path):
    one = _ready_pdf(client, tmp_path, "one.pdf", "first lighthouse note")
    two = _ready_pdf(client, tmp_path, "two.pdf", "second lighthouse note")
    syncer = client.app.state.syncer
    before = syncer.schedule_count
    assert client.delete(f"/api/files/{one['id']}").status_code == 204
    assert client.delete(f"/api/files/{two['id']}").status_code == 204
    assert syncer.schedule_count == before + 2


def test_delete_by_filename_filter_and_delete_all(client, tmp_path):
    _ready_pdf(client, tmp_path, "harbor-a.pdf", "harbor tide one")
    _ready_pdf(client, tmp_path, "harbor-b.pdf", "harbor tide two")
    kept = _ready_pdf(client, tmp_path, "garden.pdf", "basil in the garden")
    syncer = client.app.state.syncer
    before = syncer.schedule_count
    response = client.post("/api/files/delete", json={"filename": "Harbor"})
    assert response.status_code == 200
    names = {item["filename"] for item in response.json()["deleted"]}
    assert names == {"harbor-a.pdf", "harbor-b.pdf"}
    assert syncer.schedule_count == before + 1
    assert search(client, "harbor")["total"] == 0
    assert search(client, "basil")["total"] == 1

    before = syncer.schedule_count
    cleared = client.post("/api/files/delete", json={"all": True})
    assert cleared.status_code == 200
    assert {item["id"] for item in cleared.json()["deleted"]} == {kept["id"]}
    assert syncer.schedule_count == before + 1
    assert client.get("/api/files").json()["files"] == []


def test_unknown_ids_do_not_sync(client):
    syncer = client.app.state.syncer
    before = syncer.schedule_count
    response = client.post("/api/files/delete", json={"ids": ["b" * 32]})
    assert response.status_code == 200
    assert response.json()["deleted"] == []
    assert syncer.schedule_count == before
    assert client.post("/api/files/delete", json={}).status_code == 400


def test_delete_cancels_a_file_the_worker_is_still_reading(client, tmp_path):
    path = tmp_path / "slow-scan.pdf"
    make_scan_pdf(path, ["The scarlet lighthouse stands above the quiet harbor."] * 4)
    added = upload(client, path)
    response = client.post("/api/files/delete", json={"ids": [added["id"]]})
    assert response.status_code == 200
    assert response.json()["deleted"][0]["id"] == added["id"]
    time.sleep(1.2)
    assert client.get(f"/api/files/{added['id']}").status_code == 404
    assert search(client, "lighthouse")["total"] == 0
    assert not (client.app.state.settings.pdf_dir / f"{added['id']}.pdf").exists()


def test_stopped_index_does_not_publish_a_deleted_file(client, tmp_path):
    added = _ready_pdf(client, tmp_path, "harbor.pdf", "The scarlet lighthouse stands above the quiet harbor.")
    file_id = added["id"]

    def stop():
        client.delete(f"/api/files/{file_id}")
        return True

    index_pdf(client.app.state.db, client.app.state.settings, file_id, stop=stop)
    assert client.get(f"/api/files/{file_id}").status_code == 404
    assert search(client, "scarlet")["total"] == 0
