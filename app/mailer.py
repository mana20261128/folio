"""HTTPS email.

Provider order: Google Apps Script relay (GAS_MAIL_URL), then Brevo, then Resend.
With no provider, the link is logged and shown on screen.

The Apps Script web app answers with a 302 to googleusercontent.com. requests
follows that redirect (allow_redirects=True). An httpx client must set
follow_redirects=True. Success is a body of exactly "ok".
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import requests

from app.config import Settings, clean_gas_url

log = logging.getLogger("folio.mail")

COOLDOWN_SECONDS = 60
DAILY_CAP = 100
COOLDOWN_MESSAGE = (
    "Please wait a minute before sending another email to this address. "
    "รอสักครู่ก่อนส่งอีเมลซ้ำไปที่อยู่นี้"
)
CAP_MESSAGE = (
    "Today's email limit has been reached. Try again tomorrow, or ask an admin to verify the account. "
    "ถึงจำนวนอีเมลของวันนี้แล้ว ลองใหม่พรุ่งนี้ หรือให้ผู้ดูแลยืนยันบัญชี"
)
_SECRET = re.compile(r"(key=)[^&\s]+", re.IGNORECASE)


@dataclass
class Mailer:
    settings: Settings
    outbox: list[dict] = field(default_factory=list)
    _history: list[tuple[str, float, str]] = field(default_factory=list)

    @property
    def gas_url(self) -> str:
        return clean_gas_url(self.settings.gas_mail_url)

    @property
    def configured(self) -> bool:
        return bool(self.gas_url or self.settings.brevo_api_key or self.settings.resend_api_key)

    def send(self, to: str, subject: str, html: str, text: str) -> dict:
        record = {"to": to, "subject": subject, "html": html, "text": text}
        self.outbox.append(record)
        blocked = self._guard(to)
        if blocked:
            record["blocked"] = blocked["provider"]
            return blocked
        if self.gas_url and self._gas(to, subject, html, text):
            self._mark(to)
            return {"delivered": True, "provider": "gas"}
        if self.settings.brevo_api_key and self._brevo(to, subject, html):
            self._mark(to)
            return {"delivered": True, "provider": "brevo"}
        if self.settings.resend_api_key and self._resend(to, subject, html):
            self._mark(to)
            return {"delivered": True, "provider": "resend"}
        if self.configured:
            log.warning("Email providers failed for %s", to)
            return {
                "delivered": False,
                "provider": "error",
                "message": "The email could not be sent. Try again in a minute. ส่งอีเมลไม่สำเร็จ ลองใหม่อีกครั้ง",
            }
        log.warning("No email provider configured. Message for %s was not sent", to)
        return {"delivered": False, "provider": "log"}

    def _guard(self, to: str) -> dict | None:
        now = time.monotonic()
        today = _today()
        email = to.strip().lower()
        for addr, sent_at, _day in reversed(self._history):
            if addr == email and now - sent_at < COOLDOWN_SECONDS:
                return {"delivered": False, "provider": "cooldown", "message": COOLDOWN_MESSAGE}
        sent_today = sum(1 for _addr, _sent_at, day in self._history if day == today)
        if sent_today >= DAILY_CAP:
            return {"delivered": False, "provider": "cap", "message": CAP_MESSAGE}
        return None

    def _mark(self, to: str) -> None:
        self._history.append((to.strip().lower(), time.monotonic(), _today()))

    def _gas(self, to: str, subject: str, html: str, text: str) -> bool:
        url = self.gas_url
        payload = json.dumps(
            {
                "to": to,
                "subject": subject,
                "html": html,
                "text": text,
                "name": self.settings.email_from_name,
            },
            ensure_ascii=False,
        )
        try:
            response = requests.post(
                url,
                data=payload.encode("utf-8"),
                headers={"Content-Type": "text/plain;charset=utf-8"},
                timeout=20,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            log.warning("GAS relay failed via %s: %s", redact_mail_url(url), type(exc).__name__)
            return False
        body = (response.text or "").strip()
        if body == "ok":
            return True
        if response.status_code == 404:
            log.warning("GAS relay 404 via %s", gas_target_shape(url))
            return False
        log.warning(
            "GAS relay rejected the message via %s (status %s): %s",
            redact_mail_url(url),
            response.status_code,
            _safe_snippet(body),
        )
        return False

    def _brevo(self, to: str, subject: str, html: str) -> bool:
        try:
            response = requests.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={"api-key": self.settings.brevo_api_key, "accept": "application/json"},
                json={
                    "sender": {"email": self.settings.email_from, "name": self.settings.email_from_name},
                    "to": [{"email": to}],
                    "subject": subject,
                    "htmlContent": html,
                },
                timeout=20,
            )
            response.raise_for_status()
            return True
        except requests.RequestException as exc:
            log.warning("Brevo rejected the message for %s: %s", to, type(exc).__name__)
            return False

    def _resend(self, to: str, subject: str, html: str) -> bool:
        try:
            response = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {self.settings.resend_api_key}"},
                json={
                    "from": f"{self.settings.email_from_name} <{self.settings.email_from}>",
                    "to": [to],
                    "subject": subject,
                    "html": html,
                },
                timeout=20,
            )
            response.raise_for_status()
            return True
        except requests.RequestException as exc:
            log.warning("Resend rejected the message for %s: %s", to, type(exc).__name__)
            return False


def gas_target_shape(url: str) -> str:
    """Host and path ending only. Never the script id or the key value."""
    parts = urlsplit(clean_gas_url(url))
    path = parts.path.rstrip("/")
    if path.endswith("/exec"):
        ending = "/exec"
    elif path.endswith("/dev"):
        ending = "/dev"
    else:
        ending = "/other"
    names = [piece.split("=", 1)[0] for piece in (parts.query or "").split("&") if piece]
    key = "present" if "key" in names else "absent"
    return f"{parts.netloc or 'unknown-host'} …{ending} key={key}"


def redact_mail_url(url: str) -> str:
    """Drop the query string so the relay key is never written to a log."""
    parts = urlsplit(url or "")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _safe_snippet(text: str) -> str:
    return _SECRET.sub(r"\1REDACTED", text or "")[:180]


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def email_shell(title: str, body: str, link: str, link_label: str) -> str:
    return f"""
    <div style="font-family:Georgia,serif;background:#B2E7D5;padding:24px">
      <div style="max-width:480px;margin:0 auto;background:#fff;border-radius:24px;padding:28px">
        <p style="margin:0;color:#3F5C40;font-size:13px;letter-spacing:.12em">FOLIO</p>
        <h1 style="color:#3F5C40;font-size:28px;margin:8px 0 12px">{title}</h1>
        <p style="color:#3F5C40;font-size:16px;line-height:1.5">{body}</p>
        <p style="margin:22px 0"><a href="{link}" style="background:#F6694E;color:#fff;text-decoration:none;padding:12px 18px;border-radius:999px;font-weight:700">{link_label}</a></p>
        <p style="color:#3F5C40;font-size:13px;word-break:break-all">{link}</p>
        <p style="color:#3F5C40;font-size:13px">Folio · ห้องสมุดเอกสารที่ใช้ร่วมกัน</p>
      </div>
    </div>
    """
