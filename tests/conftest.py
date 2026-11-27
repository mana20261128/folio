import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def tiny_client(tmp_path):
    app = create_app(_settings(tmp_path, max_upload_bytes=200))
    with TestClient(app) as test_client:
        yield test_client


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        hf_token="",
        dataset_repo="",
        max_upload_bytes=50 * 1024 * 1024,
        max_pages=20,
    )
    values.update(overrides)
    return Settings(**values)


def upload(client: TestClient, path: Path) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            "/api/upload",
            files={"files": (path.name, handle, "application/pdf")},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["added"], body
    return body["added"][0]


def wait_ready(client: TestClient, file_id: str, timeout: float = 90) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/api/files/{file_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in ("ready", "error"):
            return last
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {file_id}: {last}")


def search(client: TestClient, query: str) -> dict:
    response = client.get("/api/search", params={"q": query})
    assert response.status_code == 200, response.text
    return response.json()
