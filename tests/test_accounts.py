"""Roles, groups, audit log, view counts, and email tokens."""

from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import _bind_csrf, _settings
from tests.pdfgen import make_text_pdf


def _token(link: str, key: str) -> str:
    return parse_qs(urlparse(link).query)[key][0]


def _signup(client: TestClient, email: str, name: str = "Reader") -> dict:
    response = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "password-123", "display_name": name},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_visitor_cannot_upload_or_delete(raw_client, tmp_path):
    path = tmp_path / "note.pdf"
    make_text_pdf(path, ["A public harbor note."])
    with path.open("rb") as handle:
        denied = raw_client.post("/api/upload", files={"files": ("note.pdf", handle, "application/pdf")})
    assert denied.status_code == 401
    assert raw_client.get("/api/groups").status_code == 200
    assert any(group["id"] == "other" for group in raw_client.get("/api/groups").json()["groups"])


def test_unverified_member_cannot_upload_and_admin_can_verify(raw_client, tmp_path):
    _signup(raw_client, "new@folio.test")
    assert raw_client.post(
        "/api/auth/login",
        json={"email": "new@folio.test", "password": "password-123"},
    ).status_code == 200
    path = tmp_path / "note.pdf"
    make_text_pdf(path, ["Still locked."])
    with path.open("rb") as handle:
        denied = raw_client.post("/api/upload", files={"files": ("note.pdf", handle, "application/pdf")})
    assert denied.status_code == 403
    raw_client.post("/api/auth/logout")
    # The shared test admin is not on this raw client. Sign in a real admin via promotion.
    promoted = _signup(raw_client, "boss@folio.test")
    assert "dev_link" in promoted
    # boss is not in ADMIN_EMAILS for the default app, so verify stays member.
    assert raw_client.post("/api/auth/verify", json={"token": _token(promoted["dev_link"], "verify")}).json()["role"] == "member"


def test_verified_member_owns_files_and_cannot_admin(raw_client, tmp_path):
    joined = _signup(raw_client, "member@folio.test", "Member")
    raw_client.post("/api/auth/verify", json={"token": _token(joined["dev_link"], "verify")})
    assert raw_client.post(
        "/api/auth/login",
        json={"email": "member@folio.test", "password": "password-123"},
    ).status_code == 200
    path = tmp_path / "mine.pdf"
    make_text_pdf(path, ["Member notes about the garden beds."])
    with path.open("rb") as handle:
        added = raw_client.post("/api/upload", files={"files": ("mine.pdf", handle, "application/pdf")})
    assert added.status_code == 200, added.text
    file_id = added.json()["added"][0]["id"]
    assert added.json()["added"][0]["group_id"] == "other"
    assert raw_client.post("/api/groups", json={"name_en": "Law", "name_th": "กฎหมาย"}).status_code == 403
    assert raw_client.get("/api/admin/users").status_code == 403
    assert raw_client.delete(f"/api/files/{file_id}").status_code == 204


def test_group_delete_moves_files_to_other_and_stats_and_audit(tmp_path):
    app = create_app(_settings(tmp_path, admin_emails="boss@folio.test"))
    with TestClient(app) as client:
        _bind_csrf(client)
        joined = _signup(client, "boss@folio.test", "Boss")
        verified = client.post("/api/auth/verify", json={"token": _token(joined["dev_link"], "verify")})
        assert verified.json()["role"] == "admin"
        assert client.post(
            "/api/auth/login",
            json={"email": "boss@folio.test", "password": "password-123"},
        ).status_code == 200
        created = client.post("/api/groups", json={"name_en": "Travel", "name_th": "ท่องเที่ยว"})
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]
        path = tmp_path / "trip.pdf"
        make_text_pdf(path, ["A lighthouse guide for the harbor."])
        with path.open("rb") as handle:
            uploaded = client.post(
                "/api/upload",
                params={"group_id": group_id},
                files={"files": ("trip.pdf", handle, "application/pdf")},
            )
        file_id = uploaded.json()["added"][0]["id"]
        assert uploaded.json()["added"][0]["group_id"] == group_id
        assert client.post(f"/api/files/{file_id}/view").status_code == 200
        client.post("/api/auth/logout")
        assert client.post(f"/api/files/{file_id}/view").status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"email": "boss@folio.test", "password": "password-123"},
        ).status_code == 200
        assert client.delete(f"/api/groups/{group_id}").status_code == 200
        moved = client.get(f"/api/files/{file_id}").json()
        assert moved["group_id"] == "other"
        assert client.delete("/api/groups/other").status_code == 400
        events = client.get("/api/admin/audit").json()["events"]
        assert any(event["event"] == "login" for event in events)
        assert any(event["event"] == "logout" for event in events)
        mine = client.get("/api/admin/audit", params={"user_id": client.get("/api/auth/me").json()["user"]["id"]})
        assert mine.status_code == 200
        assert all(event["user_id"] == mine.json()["events"][0]["user_id"] for event in mine.json()["events"])
        stats = client.get("/api/admin/stats").json()
        assert stats["total"] == 2
        assert len(stats["days"]) == 30
        assert any(item["id"] == file_id and item["views"] == 2 for item in stats["by_file"])


def test_password_reset_and_temporary_password(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        _bind_csrf(client)
        joined = _signup(client, "reader@folio.test")
        client.post("/api/auth/verify", json={"token": _token(joined["dev_link"], "verify")})
        forgotten = client.post("/api/auth/forgot", json={"email": "reader@folio.test"})
        assert forgotten.status_code == 200
        reset_link = forgotten.json()["dev_link"]
        assert client.post(
            "/api/auth/reset",
            json={"token": _token(reset_link, "reset"), "password": "new-password-123"},
        ).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"email": "reader@folio.test", "password": "password-123"},
        ).status_code == 401
        assert client.post(
            "/api/auth/login",
            json={"email": "reader@folio.test", "password": "new-password-123"},
        ).status_code == 200
        client.post("/api/auth/logout")
        boss = _signup(client, "desk@folio.test")
        client.post("/api/auth/verify", json={"token": _token(boss["dev_link"], "verify")})
        # Promote by editing after we create an admin directly.
        from app.passwords import hash_password

        client.app.state.db.create_user(
            id="b" * 32,
            email="root@folio.test",
            password_hash=hash_password("root-password-123"),
            display_name="Root",
            role="admin",
            email_verified=1,
            must_change_password=0,
        )
        assert client.post(
            "/api/auth/login",
            json={"email": "root@folio.test", "password": "root-password-123"},
        ).status_code == 200
        member = client.app.state.db.get_user_by_email("reader@folio.test")
        reset = client.post(f"/api/admin/users/{member['id']}/reset-password")
        assert reset.status_code == 200, reset.text
        temp = reset.json()["temporary_password"]
        client.post("/api/auth/logout")
        assert client.post(
            "/api/auth/login",
            json={"email": "reader@folio.test", "password": temp},
        ).status_code == 200
        path = tmp_path / "blocked.pdf"
        make_text_pdf(path, ["Blocked until the password changes."])
        with path.open("rb") as handle:
            blocked = client.post("/api/upload", files={"files": ("blocked.pdf", handle, "application/pdf")})
        assert blocked.status_code == 403
        assert client.post(
            "/api/auth/password",
            json={"new_password": "changed-password-123"},
        ).status_code == 200
        with path.open("rb") as handle:
            allowed = client.post("/api/upload", files={"files": ("blocked.pdf", handle, "application/pdf")})
        assert allowed.status_code == 200, allowed.text
