"""The bottom bar stays above the cards and receives real taps."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.main import create_app
from app.passwords import hash_password

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

CRIOS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
SHOTS = Path("/opt/cursor/artifacts")
NAV = ("#nav-search", "#nav-library", "#nav-upload", "#nav-account")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def nav_url(tmp_path_factory):
    import uvicorn

    root = tmp_path_factory.mktemp("nav")
    settings = Settings(data_dir=root / "data", dev_mode=True, admin_emails="tap@folio.test")
    app = create_app(settings)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    import urllib.request

    url = f"http://127.0.0.1:{port}"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/health", timeout=1) as response:
                if response.status == 200:
                    break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("nav server did not start")
    app.state.db.create_user(
        id="b" * 32,
        email="tap@folio.test",
        password_hash=hash_password("password-123"),
        display_name="Tap",
        role="admin",
        email_verified=1,
        must_change_password=0,
    )
    for index in range(12):
        app.state.db.insert_file(
            id=f"{index:032x}",
            filename=f"PixBeam notes {index + 1}.pdf",
            size_bytes=12,
            sha256=f"{index:064x}",
            page_count=4,
            status="ready",
            progress=100,
            detail=None,
            error=None,
            source="upload",
            source_url=None,
            group_id="other",
            owner_id=None,
            languages="both",
        )
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def _scroll(page, where: str) -> None:
    page.evaluate(
        """(where) => {
          const scroller = document.scrollingElement;
          const max = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
          scroller.scrollTop = where === 'top' ? 0 : where === 'bottom' ? max : max / 2;
        }""",
        where,
    )
    page.wait_for_timeout(80)


def _nav_hits(page) -> list[dict]:
    return page.evaluate(
        """(selectors) => selectors.map((sel) => {
          const el = document.querySelector(sel);
          const rect = el.getBoundingClientRect();
          const x = rect.left + rect.width / 2;
          const y = rect.top + rect.height / 2;
          const hit = document.elementFromPoint(x, y);
          return {
            sel,
            x, y,
            ok: !!(hit && (hit === el || el.contains(hit))),
            hit: hit ? (hit.id || String(hit.className) || hit.tagName) : null,
          };
        })""",
        list(NAV),
    )


def _assert_nav_hits(page, label: str) -> None:
    misses = [item for item in _nav_hits(page) if not item["ok"]]
    assert not misses, (label, misses)


def _tap_nav(page, selector: str, touch: bool) -> None:
    _assert_nav_hits(page, selector)
    info = next(item for item in _nav_hits(page) if item["sel"] == selector)
    if touch:
        page.touchscreen.tap(info["x"], info["y"])
    else:
        page.mouse.click(info["x"], info["y"])
    page.wait_for_timeout(200)


def _screen(page) -> str:
    return page.evaluate(
        """() => {
          if (document.querySelector('#screen-library').classList.contains('is-on')) return 'library';
          if (document.querySelector('#screen-account').classList.contains('is-on')) return 'account';
          return 'search';
        }"""
    )


def _shot(page, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / name))


def _exercise(page, base: str, touch: bool, prefix: str) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(base + "/?motion=0#library", wait_until="networkidle")
    page.wait_for_selector("#library-grid .doc-row")
    assert page.evaluate("() => document.getElementById('dock').parentElement === document.body")
    assert page.evaluate("() => getComputedStyle(document.getElementById('dock')).position") == "fixed"
    assert int(page.evaluate("() => getComputedStyle(document.getElementById('dock')).zIndex")) >= 1000

    for where in ("top", "middle", "bottom"):
        _scroll(page, where)
        _assert_nav_hits(page, f"{prefix} groups {where}")
        _shot(page, f"nav_{prefix}_groups_{where}.png")
    cleared = page.evaluate(
        """() => {
          const last = document.querySelector('#library-grid .doc-row:last-child').getBoundingClientRect();
          const dock = document.getElementById('dock').getBoundingClientRect();
          return last.bottom <= dock.top + 1;
        }"""
    )
    assert cleared, "last group card is hidden behind the tab bar"

    _scroll(page, "bottom")
    _tap_nav(page, "#nav-search", touch)
    assert _screen(page) == "search"
    for where in ("top", "bottom"):
        _scroll(page, where)
        _assert_nav_hits(page, f"{prefix} home {where}")
    _shot(page, f"nav_{prefix}_home_bottom.png")
    _tap_nav(page, "#nav-account", touch)
    assert _screen(page) == "account" and page.evaluate("() => location.hash") == "#account"
    _scroll(page, "bottom")
    _assert_nav_hits(page, f"{prefix} account bottom")
    _shot(page, f"nav_{prefix}_account_bottom.png")
    assert page.locator("#viewer").is_hidden()
    _tap_nav(page, "#nav-upload", touch)
    assert _screen(page) == "account" and page.evaluate("() => location.hash") == "#upload"
    _tap_nav(page, "#nav-library", touch)
    assert _screen(page) == "library"

    page.goto(base + "/?motion=0", wait_until="networkidle")
    page.locator("#hero-cta").evaluate("el => el.scrollIntoView({ block: 'center' })")
    box = page.locator("#hero-cta").bounding_box()
    assert box
    if touch:
        page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    else:
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_timeout(150)
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "q"
    page.locator("#see-all").evaluate("el => el.scrollIntoView({ block: 'center' })")
    see = page.locator("#see-all").bounding_box()
    if touch:
        page.touchscreen.tap(see["x"] + see["width"] / 2, see["y"] + see["height"] / 2)
    else:
        page.mouse.click(see["x"] + see["width"] / 2, see["y"] + see["height"] / 2)
    page.wait_for_timeout(200)
    assert _screen(page) == "library"
    assert not errors, errors


def test_bottom_nav_receives_taps_at_every_scroll_position(nav_url):
    with sync_playwright() as playwright:
        webkit = playwright.webkit.launch()
        chromium = playwright.chromium.launch()
        try:
            iphone = dict(playwright.devices["iPhone 13"])
            iphone["user_agent"] = CRIOS_UA
            iphone["has_touch"] = True
            iphone["is_mobile"] = True
            pixel = dict(playwright.devices["Pixel 7"])
            pixel["has_touch"] = True
            pixel["is_mobile"] = True
            for browser, options, touch, prefix in (
                (webkit, iphone, True, "iphone"),
                (chromium, pixel, True, "pixel"),
            ):
                context = browser.new_context(**options)
                page = context.new_page()
                try:
                    _exercise(page, nav_url, touch, prefix)
                finally:
                    context.close()
        finally:
            webkit.close()
            chromium.close()
