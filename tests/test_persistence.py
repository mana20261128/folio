"""Account writes reach the dataset sync, and email links stay off the API."""

import logging
import re

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.sync import DatasetSync
from tests.conftest import _bind_csrf, _settings, wait_ready
from tests.pdfgen import make_text_pdf
from tests.test_accounts import _signup, _token


def test_account_and_group_writes_schedule_sync(tmp_path):
    app = create_app(_settings(tmp_path, admin_emails="boss@folio.test"))
    syncer = app.state.syncer
    with TestClient(app) as client:
        _bind_csrf(client)

        def once(action):
            before = syncer.schedule_count
            result = action()
            assert syncer.schedule_count == before + 1
            return result

        joined = once(lambda: _signup(client, "boss@folio.test", "Boss"))
        once(lambda: client.post("/api/auth/verify", json={"token": _token(joined["dev_link"], "verify")}))
        once(lambda: client.post("/api/auth/login", json={"email": "boss@folio.test", "password": "password-123"}))
        once(lambda: client.post("/api/auth/profile", json={"display_name": "Bossy"}))
        once(
            lambda: client.post(
                "/api/auth/password",
                json={"current_password": "password-123", "new_password": "password-456"},
            )
        )
        created = once(lambda: client.post("/api/groups", json={"name_en": "Law", "name_th": "กฎหมาย"}))
        group_id = created.json()["id"]
        once(
            lambda: client.patch(
                f"/api/groups/{group_id}",
                json={"name_en": "Case law", "name_th": "กฎหมาย"},
            )
        )
        path = tmp_path / "note.pdf"
        make_text_pdf(path, ["A note that can be counted."])
        with path.open("rb") as handle:
            uploaded = client.post("/api/upload", files={"files": ("note.pdf", handle, "application/pdf")})
        file_id = uploaded.json()["added"][0]["id"]
        wait_ready(client, file_id)
        once(lambda: client.post(f"/api/files/{file_id}/view"))
        once(lambda: client.post("/api/files/" + file_id + "/group", json={"group_id": group_id}))
        once(lambda: client.delete(f"/api/groups/{group_id}"))
        once(lambda: client.post("/api/auth/logout"))
        failed = client.post("/api/auth/login", json={"email": "boss@folio.test", "password": "nope"})
        assert failed.status_code == 401
        assert syncer.schedule_count >= 1


def test_prompt_sync_is_not_held_behind_view_debounce(tmp_path):
    settings = _settings(tmp_path, hf_token="token", dataset_repo="org/folio")
    syncer = DatasetSync(settings, Database(settings.db_path))
    pushed: list[str] = []
    syncer._push = lambda: pushed.append("push")  # type: ignore[method-assign]
    syncer.schedule(soon=False)
    waiting = syncer._due
    syncer.schedule(soon=False)
    assert syncer._due == waiting
    assert syncer.schedule_count == 2
    syncer.schedule(soon=True)
    assert syncer._due is not None and syncer._due < waiting
    syncer.flush()
    assert pushed == ["push"]
    syncer.flush()
    assert pushed == ["push"]


def test_shutdown_flushes_a_waiting_sync(tmp_path):
    app = create_app(_settings(tmp_path, hf_token="token", dataset_repo="org/folio"))
    pushed: list[str] = []
    app.state.syncer.restore = lambda: None
    app.state.syncer._push = lambda: pushed.append("push")
    with TestClient(app) as client:
        _bind_csrf(client)
        _signup(client, "later@folio.test")
        assert pushed == []
    assert pushed == ["push"]


def test_signup_does_not_return_or_log_the_token(tmp_path, caplog, monkeypatch):
    monkeypatch.delenv("DEV_MODE", raising=False)
    assert Settings.from_env().dev_mode is False
    app = create_app(_settings(tmp_path, dev_mode=False))
    with TestClient(app) as client:
        _bind_csrf(client)
        with caplog.at_level(logging.INFO):
            body = _signup(client, "quiet@folio.test")
            forgotten = client.post("/api/auth/forgot", json={"email": "quiet@folio.test"})
        assert forgotten.status_code == 200
        assert "dev_link" not in body
        assert "dev_link" not in forgotten.json()
        assert "verify=" not in body.get("message", "")
        assert client.post("/api/auth/verify", json={"token": "not-a-real-token"}).status_code == 400
    text = caplog.text
    assert "?verify=" not in text
    assert "?reset=" not in text
    assert re.search(r"Issued verify email for user \S+ token .{2}….{2}", text)
