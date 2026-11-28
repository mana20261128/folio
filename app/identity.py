"""Accounts, groups, sessions, and the admin desk."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Settings
from app.db import OTHER_GROUP_ID, Database, utc_now
from app.mailer import Mailer, email_shell
from app.passwords import hash_password, new_token, temporary_password, token_hash, verify_password

log = logging.getLogger("folio.identity")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SLUG = re.compile(r"[^a-z0-9]+")
SESSION_COOKIE = "folio_session"
CSRF_COOKIE = "folio_csrf"


class SignupIn(BaseModel):
    email: str
    password: str
    display_name: str


class LoginIn(BaseModel):
    email: str
    password: str


class TokenIn(BaseModel):
    token: str


class ResetIn(BaseModel):
    token: str
    password: str


class ForgotIn(BaseModel):
    email: str


class ProfileIn(BaseModel):
    display_name: str | None = None
    current_password: str | None = None
    new_password: str | None = None


class EmailChangeIn(BaseModel):
    email: str
    current_password: str


class GroupIn(BaseModel):
    name_en: str
    name_th: str


class GroupMoveIn(BaseModel):
    group_id: str


class UserEditIn(BaseModel):
    display_name: str | None = None
    email: str | None = None
    role: str | None = None


class RateLimit:
    def __init__(self, limit: int = 8, window: int = 600):
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.time()
        bucket = self._hits[key]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            raise HTTPException(429, "Too many attempts. Wait a few minutes and try again.")
        bucket.append(now)


def _future(hours: float) -> str:
    moment = datetime.now(timezone.utc) + timedelta(hours=hours)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_email(value: str) -> str:
    email = (value or "").strip().lower()
    if not _EMAIL.fullmatch(email) or len(email) > 200:
        raise HTTPException(400, "Enter a valid email address")
    return email


def _password_ok(password: str) -> str:
    if not password or len(password) < 8 or len(password) > 200:
        raise HTTPException(400, "Use a password of at least 8 characters")
    return password


def _slug(name: str) -> str:
    base = _SLUG.sub("-", name.lower()).strip("-") or "group"
    return base[:40]


def cookie_secure(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip() == "https"


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:80]
    if request.client is None:
        return ""
    return request.client.host


def public_user(row) -> dict:
    return {
        "id": row["id"],
        "email": row["email"],
        "display_name": row["display_name"],
        "role": row["role"],
        "email_verified": bool(row["email_verified"]),
        "must_change_password": bool(row["must_change_password"]),
    }


def _redacted(token: str) -> str:
    if len(token) < 12:
        return "redacted"
    return f"{token[:2]}…{token[-2:]}"


def mount_identity(app: FastAPI, settings: Settings, db: Database, mailer: Mailer) -> None:
    limiter = RateLimit()
    syncer = app.state.syncer

    def sync_soon() -> None:
        syncer.schedule(soon=True)

    def sync_later() -> None:
        syncer.schedule(soon=False)

    def session_user(request: Request):
        raw = request.cookies.get(SESSION_COOKIE)
        if not raw:
            return None
        row = db.session_user(token_hash(raw))
        if row is None or row["session_expires"] < utc_now():
            return None
        return row

    def require_user(request: Request):
        user = session_user(request)
        if user is None:
            raise HTTPException(401, "Sign in to continue")
        if user["must_change_password"] and request.url.path not in {
            "/api/auth/password",
            "/api/auth/logout",
            "/api/auth/me",
        }:
            raise HTTPException(403, "Change the temporary password before continuing")
        return user

    def require_verified(request: Request):
        user = require_user(request)
        if not user["email_verified"]:
            raise HTTPException(403, "Verify your email before adding files")
        return user

    def require_admin(request: Request):
        user = require_user(request)
        if user["role"] != "admin":
            raise HTTPException(403, "An admin has to do that")
        return user

    def can_delete(user, row) -> bool:
        if user is None or user["must_change_password"]:
            return False
        if user["role"] == "admin":
            return True
        return bool(row["owner_id"]) and row["owner_id"] == user["id"]

    def set_session(response, request: Request, user_id: str):
        raw = new_token()
        csrf = new_token()
        db.create_session(token_hash(raw), user_id, csrf, _future(24 * 14))
        response.set_cookie(
            SESSION_COOKIE,
            raw,
            httponly=True,
            samesite="lax",
            secure=cookie_secure(request),
            max_age=14 * 24 * 3600,
            path="/",
        )
        return csrf

    def send_link(email: str, purpose: str, user_id: str, new_email: str | None = None) -> tuple[str, dict]:
        raw = new_token()
        hours = 1 if purpose == "reset" else 24
        db.create_email_token(token_hash(raw), user_id, purpose, _future(hours), new_email)
        link = f"{settings.public_base_url}/?{purpose}={raw}"
        if purpose == "reset":
            subject = "Reset your Folio password / ตั้งรหัสผ่าน Folio ใหม่"
            title = "Reset your password"
            body = "Choose a new password. This link expires in one hour. ลิงก์นี้ใช้ได้ 1 ชั่วโมง"
            label = "Choose a new password"
        else:
            subject = "Verify your Folio email / ยืนยันอีเมล Folio"
            title = "Verify your email"
            body = "Confirm this address to add documents. ยืนยันอีเมลนี้เพื่อเพิ่มเอกสาร"
            label = "Verify email"
        result = mailer.send(email, subject, email_shell(title, body, link, label), f"{body}\n{link}")
        log.info("Issued %s email for user %s token %s", purpose, user_id, _redacted(raw))
        return link, result

    def mail_payload(link: str, result: dict, dev_message: str, public_message: str) -> dict:
        payload = {"ok": True, "delivered": bool(result.get("delivered"))}
        if result.get("message"):
            payload["message"] = result["message"]
        if result.get("provider") == "log" and not result.get("delivered"):
            if settings.dev_mode:
                payload["dev_link"] = link
                payload.setdefault("message", dev_message)
            else:
                payload.setdefault("message", public_message)
        return payload

    app.state.session_user = session_user
    app.state.can_delete = can_delete
    app.state.require_verified = require_verified

    @app.get("/api/auth/csrf")
    def csrf(request: Request):
        token = request.cookies.get(CSRF_COOKIE) or new_token()
        response = JSONResponse({"csrf": token})
        if request.cookies.get(CSRF_COOKIE) != token:
            response.set_cookie(
                CSRF_COOKIE,
                token,
                httponly=False,
                samesite="lax",
                secure=cookie_secure(request),
                max_age=14 * 24 * 3600,
                path="/",
            )
        return response

    @app.get("/api/auth/me")
    def me(request: Request):
        user = session_user(request)
        return {"user": public_user(user) if user else None}

    @app.post("/api/auth/signup")
    def signup(body: SignupIn, request: Request):
        limiter.check("signup:" + client_ip(request))
        email = _norm_email(body.email)
        password = _password_ok(body.password)
        name = (body.display_name or "").strip()
        if not name or len(name) > 80:
            raise HTTPException(400, "Enter a display name")
        if db.get_user_by_email(email):
            raise HTTPException(409, "That email is already registered")
        user_id = uuid.uuid4().hex
        db.create_user(
            id=user_id,
            email=email,
            password_hash=hash_password(password),
            display_name=name,
            role="member",
            email_verified=0,
            must_change_password=0,
        )
        link, result = send_link(email, "verify", user_id)
        sync_soon()
        return mail_payload(
            link,
            result,
            "Email is not configured. Use the verification link shown here, or ask an admin to verify you.",
            "Email is not configured. Ask an admin to verify this account.",
        )

    @app.post("/api/auth/login")
    def login(body: LoginIn, request: Request):
        ip = client_ip(request)
        limiter.check("login:" + ip)
        email = (body.email or "").strip().lower()
        user = db.get_user_by_email(email) if email else None
        if user is None or not verify_password(body.password or "", user["password_hash"]):
            db.add_audit(user["id"] if user else None, email, "login_failed", ip, request.headers.get("user-agent"))
            sync_later()
            raise HTTPException(401, "Email or password is wrong")
        db.add_audit(user["id"], user["email"], "login", ip, request.headers.get("user-agent"))
        response = JSONResponse({"user": public_user(user)})
        set_session(response, request, user["id"])
        sync_later()
        return response

    @app.post("/api/auth/logout")
    def logout(request: Request):
        user = session_user(request)
        raw = request.cookies.get(SESSION_COOKIE)
        changed = False
        if raw:
            db.delete_session(token_hash(raw))
            changed = True
        if user:
            db.add_audit(user["id"], user["email"], "logout", client_ip(request), request.headers.get("user-agent"))
            changed = True
        if changed:
            sync_later()
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.post("/api/auth/verify")
    def verify(body: TokenIn):
        row = db.take_email_token(token_hash(body.token), "verify")
        if row is None:
            raise HTTPException(400, "That verification link is invalid or expired")
        user = db.get_user(row["user_id"])
        if user is None:
            raise HTTPException(400, "That verification link is invalid or expired")
        role = "admin" if user["email"] in settings.admin_email_set() else user["role"]
        db.update_user(user["id"], email_verified=1, role=role)
        sync_soon()
        return {"ok": True, "role": role}

    @app.post("/api/auth/forgot")
    def forgot(body: ForgotIn, request: Request):
        limiter.check("forgot:" + client_ip(request))
        email = (body.email or "").strip().lower()
        user = db.get_user_by_email(email) if _EMAIL.fullmatch(email or "") else None
        if not user:
            return {"ok": True, "delivered": mailer.configured}
        link, result = send_link(user["email"], "reset", user["id"])
        sync_soon()
        return mail_payload(
            link,
            result,
            "Email is not configured. Use the reset link shown here.",
            "Email is not configured. Ask an admin to reset this password.",
        )

    @app.post("/api/auth/reset")
    def reset(body: ResetIn):
        password = _password_ok(body.password)
        row = db.take_email_token(token_hash(body.token), "reset")
        if row is None:
            raise HTTPException(400, "That reset link is invalid or expired")
        db.update_user(row["user_id"], password_hash=hash_password(password), must_change_password=0)
        db.delete_user_sessions(row["user_id"])
        sync_soon()
        return {"ok": True}

    @app.post("/api/auth/password")
    def change_password(body: ProfileIn, request: Request):
        user = session_user(request)
        if user is None:
            raise HTTPException(401, "Sign in to continue")
        if not body.new_password:
            raise HTTPException(400, "Enter a new password")
        if not user["must_change_password"]:
            if not body.current_password or not verify_password(body.current_password, user["password_hash"]):
                raise HTTPException(401, "Current password is wrong")
        password = _password_ok(body.new_password)
        db.update_user(user["id"], password_hash=hash_password(password), must_change_password=0)
        sync_soon()
        return {"ok": True}

    @app.post("/api/auth/profile")
    def profile(body: ProfileIn, request: Request):
        user = require_user(request)
        name = (body.display_name or "").strip()
        if not name or len(name) > 80:
            raise HTTPException(400, "Enter a display name")
        db.update_user(user["id"], display_name=name)
        sync_soon()
        return {"user": public_user(db.get_user(user["id"]))}

    @app.post("/api/auth/email")
    def change_email(body: EmailChangeIn, request: Request):
        user = require_user(request)
        if not verify_password(body.current_password or "", user["password_hash"]):
            raise HTTPException(401, "Current password is wrong")
        email = _norm_email(body.email)
        if email == user["email"]:
            return {"ok": True}
        if db.get_user_by_email(email):
            raise HTTPException(409, "That email is already registered")
        link, result = send_link(email, "email", user["id"], new_email=email)
        sync_soon()
        return mail_payload(
            link,
            result,
            "Email is not configured. Open the verification link to confirm the new address.",
            "Email is not configured. Ask an admin to confirm the new address.",
        )

    @app.post("/api/auth/verify-email")
    def verify_email(body: TokenIn):
        row = db.take_email_token(token_hash(body.token), "email")
        if row is None or not row["new_email"]:
            raise HTTPException(400, "That verification link is invalid or expired")
        email = row["new_email"]
        role = "admin" if email in settings.admin_email_set() else None
        fields = {"email": email, "email_verified": 1}
        if role:
            fields["role"] = role
        db.update_user(row["user_id"], **fields)
        sync_soon()
        return {"ok": True}

    @app.get("/api/groups")
    def groups():
        return {
            "groups": [
                {
                    "id": row["id"],
                    "slug": row["slug"],
                    "name_en": row["name_en"],
                    "name_th": row["name_th"],
                    "builtin": bool(row["builtin"]),
                    "file_count": int(row["file_count"]),
                }
                for row in db.list_groups()
            ]
        }

    @app.post("/api/groups")
    def create_group(body: GroupIn, request: Request):
        require_admin(request)
        name_en = body.name_en.strip()
        name_th = body.name_th.strip() or name_en
        if not name_en or len(name_en) > 80 or len(name_th) > 80:
            raise HTTPException(400, "Enter a group name")
        group_id = uuid.uuid4().hex
        slug = _slug(name_en) + "-" + group_id[:6]
        db.create_group(group_id, slug, name_en, name_th)
        sync_soon()
        return {"id": group_id}

    @app.patch("/api/groups/{group_id}")
    def rename_group(group_id: str, body: GroupIn, request: Request):
        require_admin(request)
        if not db.rename_group(group_id, body.name_en.strip(), (body.name_th or body.name_en).strip()):
            raise HTTPException(404, "Group not found")
        sync_soon()
        return {"ok": True}

    @app.delete("/api/groups/{group_id}")
    def remove_group(group_id: str, request: Request):
        require_admin(request)
        if group_id == OTHER_GROUP_ID:
            raise HTTPException(400, "The Other group stays")
        if not db.delete_group(group_id):
            raise HTTPException(404, "Group not found")
        sync_soon()
        return {"ok": True}

    @app.post("/api/files/{file_id}/group")
    def move_file(file_id: str, body: GroupMoveIn, request: Request):
        user = require_user(request)
        row = db.get_file(file_id)
        group = db.get_group(body.group_id)
        if row is None or group is None:
            raise HTTPException(404, "File not found")
        if user["role"] != "admin" and row["owner_id"] != user["id"]:
            raise HTTPException(403, "You can only move your own files")
        db.update_file(file_id, group_id=body.group_id)
        sync_soon()
        return {"ok": True}

    @app.post("/api/files/{file_id}/view")
    def record_view(file_id: str, request: Request):
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "File not found")
        user = session_user(request)
        db.add_view(file_id, user["id"] if user else None)
        sync_later()
        return {"ok": True}

    @app.get("/api/admin/users")
    def admin_users(request: Request):
        require_admin(request)
        return {"users": [public_user(row) for row in db.list_users()]}

    @app.patch("/api/admin/users/{user_id}")
    def admin_edit_user(user_id: str, body: UserEditIn, request: Request):
        actor = require_admin(request)
        user = db.get_user(user_id)
        if user is None:
            raise HTTPException(404, "User not found")
        fields = {}
        if body.display_name is not None:
            name = body.display_name.strip()
            if not name:
                raise HTTPException(400, "Enter a display name")
            fields["display_name"] = name
        if body.email is not None:
            email = _norm_email(body.email)
            other = db.get_user_by_email(email)
            if other and other["id"] != user_id:
                raise HTTPException(409, "That email is already registered")
            fields["email"] = email
        if body.role is not None:
            if body.role not in ("member", "admin"):
                raise HTTPException(400, "Role must be member or admin")
            if user_id == actor["id"] and body.role != "admin":
                raise HTTPException(400, "Keep at least one admin")
            fields["role"] = body.role
        if fields:
            db.update_user(user_id, **fields)
            sync_soon()
        return {"user": public_user(db.get_user(user_id))}

    @app.post("/api/admin/users/{user_id}/verify")
    def admin_verify(user_id: str, request: Request):
        require_admin(request)
        user = db.get_user(user_id)
        if user is None:
            raise HTTPException(404, "User not found")
        role = "admin" if user["email"] in settings.admin_email_set() else user["role"]
        db.update_user(user_id, email_verified=1, role=role)
        sync_soon()
        return {"user": public_user(db.get_user(user_id))}

    @app.post("/api/admin/users/{user_id}/reset-password")
    def admin_reset(user_id: str, request: Request):
        require_admin(request)
        user = db.get_user(user_id)
        if user is None:
            raise HTTPException(404, "User not found")
        temp = temporary_password()
        db.update_user(user_id, password_hash=hash_password(temp), must_change_password=1)
        db.delete_user_sessions(user_id)
        link, result = send_link(user["email"], "reset", user_id)
        sync_soon()
        payload = mail_payload(
            link,
            result,
            "Email is not configured. Share the reset link with this person.",
            "Email is not configured. Share the temporary password with this person.",
        )
        payload["temporary_password"] = temp
        return payload

    @app.delete("/api/admin/users/{user_id}")
    def admin_delete_user(user_id: str, request: Request):
        actor = require_admin(request)
        if user_id == actor["id"]:
            raise HTTPException(400, "You cannot delete your own account here")
        if db.get_user(user_id) is None:
            raise HTTPException(404, "User not found")
        db.delete_user(user_id)
        sync_soon()
        return {"ok": True}

    @app.get("/api/admin/audit")
    def admin_audit(request: Request, user_id: str | None = None, offset: int = 0, limit: int = 20):
        require_admin(request)
        limit = max(1, min(limit, 50))
        offset = max(0, offset)
        rows, total = db.list_audit(user_id, limit, offset)
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "events": [
                {
                    "id": row["id"],
                    "user_id": row["user_id"],
                    "email": row["email"],
                    "event": row["event"],
                    "ip": row["ip"],
                    "user_agent": row["user_agent"],
                    "created_at": row["created_at"],
                }
                for row in rows
            ]
        }

    @app.get("/api/admin/stats")
    def admin_stats(request: Request):
        require_admin(request)
        stats = db.view_stats()
        by_day = {row["day"]: int(row["views"]) for row in stats["days"]}
        start = datetime.now(timezone.utc).date() - timedelta(days=29)
        days = []
        for offset in range(30):
            day = (start + timedelta(days=offset)).isoformat()
            days.append({"day": day, "views": by_day.get(day, 0)})
        return {
            "total": stats["total"],
            "by_file": [
                {"id": row["id"], "filename": row["filename"], "group_id": row["group_id"], "views": int(row["views"])}
                for row in stats["by_file"]
            ],
            "by_group": [
                {"id": row["id"], "name_en": row["name_en"], "name_th": row["name_th"], "views": int(row["views"])}
                for row in stats["by_group"]
            ],
            "top": [
                {"id": row["id"], "filename": row["filename"], "views": int(row["views"])}
                for row in stats["by_file"][:10]
            ],
            "days": days,
        }
