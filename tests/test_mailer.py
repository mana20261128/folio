"""GAS relay: follow the Apps Script redirect, accept only 'ok', hide the key."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

from app.config import Settings
from app.config import clean_gas_url
from app.mailer import CAP_MESSAGE, COOLDOWN_MESSAGE, DAILY_CAP, Mailer, gas_target_shape, redact_mail_url


SECRET = "super-secret-key"
GAS = f"http://relay.test/macros/s/ABC/exec?key={SECRET}"


def settings(**overrides) -> Settings:
    base = dict(
        data_dir=Path("/tmp/folio-mail-test"),
        gas_mail_url="",
        brevo_api_key="",
        resend_api_key="",
        email_from="folio@localhost",
        email_from_name="Folio",
    )
    base.update(overrides)
    return Settings(**base)


class _Response:
    def __init__(self, text: str, status_code: int = 200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")


def test_gas_posts_plain_json_and_accepts_ok(monkeypatch):
    calls = []

    def fake_post(url, data=None, headers=None, timeout=None, allow_redirects=None, **kwargs):
        calls.append(
            {
                "url": url,
                "data": data,
                "headers": headers,
                "timeout": timeout,
                "allow_redirects": allow_redirects,
                "json": kwargs.get("json"),
            }
        )
        return _Response("ok")

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=GAS, brevo_api_key="should-not-run"))
    result = mailer.send("Ada@Example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result == {"delivered": True, "provider": "gas"}
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == GAS
    assert call["allow_redirects"] is True
    assert call["headers"]["Content-Type"] == "text/plain;charset=utf-8"
    assert call["json"] is None
    body = json.loads(call["data"].decode("utf-8"))
    assert body == {
        "to": "Ada@Example.com",
        "subject": "Hello",
        "html": "<p>Hi</p>",
        "text": "Hi",
        "name": "Folio",
    }


def test_gas_failure_is_logged_without_the_key_and_falls_through(monkeypatch, caplog):
    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        if "relay.test" in url:
            return _Response("denied key=super-secret-key", status_code=200)
        return _Response("{}", status_code=200)

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=GAS, brevo_api_key="brevo-key"))
    with caplog.at_level("WARNING"):
        result = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result["provider"] == "brevo"
    assert result["delivered"] is True
    assert calls[0] == GAS
    assert "api.brevo.com" in calls[1]
    logged = caplog.text
    assert SECRET not in logged
    assert "key=REDACTED" in logged
    assert redact_mail_url(GAS) in logged
    assert "key=" not in redact_mail_url(GAS)


def test_anything_but_ok_is_a_failure(monkeypatch):
    monkeypatch.setattr("app.mailer.requests.post", lambda *args, **kwargs: _Response("OK"))
    mailer = Mailer(settings(gas_mail_url=GAS))
    result = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result["delivered"] is False
    assert result["provider"] == "error"


def test_provider_order_is_gas_then_brevo_then_resend(monkeypatch):
    seen = []

    def fake_post(url, **kwargs):
        seen.append(url)
        if "resend.com" in url:
            return _Response("{}", status_code=200)
        return _Response("no", status_code=500)

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=GAS, brevo_api_key="b", resend_api_key="r"))
    result = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result["provider"] == "resend"
    assert "relay.test" in seen[0]
    assert "brevo.com" in seen[1]
    assert "resend.com" in seen[2]


def test_no_provider_logs_and_does_not_call_the_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network")

    monkeypatch.setattr("app.mailer.requests.post", boom)
    mailer = Mailer(settings())
    result = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "the link")
    assert result == {"delivered": False, "provider": "log"}
    assert mailer.configured is False


def test_per_address_cooldown_is_sixty_seconds(monkeypatch):
    calls = {"n": 0}

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        return _Response("ok")

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=GAS))
    first = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    second = mailer.send("Ada@Example.com", "Hello", "<p>Hi</p>", "Hi")
    other = mailer.send("bea@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert first["delivered"] is True
    assert second["delivered"] is False
    assert second["provider"] == "cooldown"
    assert second["message"] == COOLDOWN_MESSAGE
    assert other["delivered"] is True
    assert calls["n"] == 2
    mailer._history[-1] = (mailer._history[-1][0], mailer._history[-1][1] - 61, mailer._history[-1][2])
    mailer._history[0] = (mailer._history[0][0], mailer._history[0][1] - 61, mailer._history[0][2])
    again = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert again["delivered"] is True


def test_daily_cap_stops_before_the_relay(monkeypatch):
    calls = {"n": 0}

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        return _Response("ok")

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=GAS))
    from app.mailer import _today

    day = _today()
    mailer._history = [(f"person{i}@example.com", 0.0, day) for i in range(DAILY_CAP)]
    result = mailer.send("new@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result["delivered"] is False
    assert result["provider"] == "cap"
    assert result["message"] == CAP_MESSAGE
    assert calls["n"] == 0


def test_gas_url_strips_quotes_and_404_logs_shape_without_the_key(monkeypatch, caplog):
    quoted = f'  "https://script.google.com/macros/s/DEPLOYMENT/exec?key={SECRET}"  '
    assert clean_gas_url(quoted) == f"https://script.google.com/macros/s/DEPLOYMENT/exec?key={SECRET}"
    seen = {}

    def fake_post(url, **kwargs):
        seen["url"] = url
        return _Response("missing", status_code=404)

    monkeypatch.setattr("app.mailer.requests.post", fake_post)
    mailer = Mailer(settings(gas_mail_url=quoted))
    with caplog.at_level("WARNING"):
        result = mailer.send("ada@example.com", "Hello", "<p>Hi</p>", "Hi")
    assert result["delivered"] is False
    assert seen["url"] == clean_gas_url(quoted)
    assert SECRET not in caplog.text
    assert "DEPLOYMENT" not in caplog.text
    assert gas_target_shape(quoted) in caplog.text
    assert "script.google.com …/exec key=present" in caplog.text
    dev = "https://script.google.com/macros/s/ABC/dev"
    assert gas_target_shape(dev) == "script.google.com …/dev key=absent"


def test_redirect_to_ok_is_success():
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            seen["body"] = self.rfile.read(length)
            seen["type"] = self.headers.get("Content-Type")
            seen["path"] = self.path
            self.send_response(302)
            self.send_header("Location", "/done")
            self.end_headers()

        def do_GET(self):
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/exec?key={SECRET}"
        mailer = Mailer(settings(gas_mail_url=url))
        result = mailer.send("ada@example.com", "Hello", "<b>Hi</b>", "Hi")
    finally:
        server.shutdown()
        thread.join(timeout=2)
    assert result == {"delivered": True, "provider": "gas"}
    assert seen["type"] == "text/plain;charset=utf-8"
    assert SECRET in seen["path"]
    assert json.loads(seen["body"])["to"] == "ada@example.com"
