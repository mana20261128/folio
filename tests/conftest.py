import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _bind_csrf(client: TestClient) -> None:
    original = client.request

    def request(method, url, **kwargs):
        if method.lower() in {"post", "put", "patch", "delete"}:
            headers = dict(kwargs.pop("headers", None) or {})
            if not any(key.lower() == "x-csrf-token" for key in headers):
                token = client.cookies.get("folio_csrf")
                if not token:
                    original("GET", "/api/auth/csrf")
                    token = client.cookies.get("folio_csrf")
                headers["X-CSRF-Token"] = token
            kwargs["headers"] = headers
        return original(method, url, **kwargs)

    client.request = request


def _login_admin(client: TestClient) -> None:
    from app.passwords import hash_password

    db = client.app.state.db
    if db.get_user_by_email("admin@folio.test") is None:
        db.create_user(
            id="a" * 32,
            email="admin@folio.test",
            password_hash=hash_password("admin-pass-123"),
            display_name="Test Admin",
            role="admin",
            email_verified=1,
            must_change_password=0,
        )
    response = client.post(
        "/api/auth/login",
        json={"email": "admin@folio.test", "password": "admin-pass-123"},
    )
    assert response.status_code == 200, response.text


@pytest.fixture()
def client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as test_client:
        _bind_csrf(test_client)
        _login_admin(test_client)
        yield test_client


@pytest.fixture()
def raw_client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as test_client:
        _bind_csrf(test_client)
        yield test_client


@pytest.fixture()
def tiny_client(tmp_path):
    app = create_app(_settings(tmp_path, max_upload_bytes=200))
    with TestClient(app) as test_client:
        _bind_csrf(test_client)
        _login_admin(test_client)
        yield test_client


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        hf_token="",
        dataset_repo="",
        max_upload_bytes=50 * 1024 * 1024,
        max_pages=20,
        dev_mode=True,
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
