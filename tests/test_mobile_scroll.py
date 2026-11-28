"""Mobile WebKit and Chromium checks for page overflow and vertical scrolling.

Skipped when Playwright's WebKit browser is not installed. Install it with
``python -m playwright install webkit chromium`` and run pytest as usual.
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.db import Database
from app.main import create_app
from tests.pdfgen import make_text_pdf

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

CRIOS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
LONG_NAMES = [
    "Grade_5_band_All_I_want_for_Christmas_is_you-piano_1794620927469.pdf",
    "All_I_Want_For_Christmas_Is_You_-_Annotated_Sheet_Music.pdf",
]
SHOTS = Path("/opt/cursor/artifacts")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _seed(settings: Settings) -> None:
    settings.pdf_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbs_dir.mkdir(parents=True, exist_ok=True)
    names = LONG_NAMES + [f"shelf-notes-{index:02d}.pdf" for index in range(1, 12)]
    db = Database(settings.db_path)
    db.open()
    db.init()
    long_pages = [
        "Page one of the Christmas piano score.",
        "zebraquartz page two of the annotated score.",
        "Page three of the Christmas piano score.",
        "Page four of the Christmas piano score.",
    ]
    for index, name in enumerate(names):
        file_id = f"{index + 1:032x}"
        pdf = settings.pdf_dir / f"{file_id}.pdf"
        page_texts = long_pages if name == LONG_NAMES[0] else ["The harbor light keeps the night boats off the stone piers."]
        make_text_pdf(pdf, page_texts)
        db.insert_file(
            id=file_id,
            filename=name,
            size_bytes=pdf.stat().st_size,
            sha256=f"{index:064x}",
            page_count=len(page_texts),
            status="ready",
            progress=100,
            detail=f"{len(page_texts)} pages indexed",
            error=None,
            source="upload",
            source_url=None,
            languages="en",
        )
        db.replace_pages(file_id, [(number, "text", text) for number, text in enumerate(page_texts, start=1)])
    multi_id = f"{len(names) + 1:032x}"
    multi_pdf = settings.pdf_dir / f"{multi_id}.pdf"
    make_text_pdf(multi_pdf, [
        "Page one. The scarlet lighthouse stands above the quiet harbor.",
        "Page two. Night boats pass between the stone piers.",
        "Page three. Annual maintenance of the lens is scheduled for March.",
    ])
    db.insert_file(
        id=multi_id,
        filename="multi-page-notes.pdf",
        size_bytes=multi_pdf.stat().st_size,
        sha256=f"{99:064x}",
        page_count=3,
        status="ready",
        progress=100,
        detail="3 pages indexed",
        error=None,
        source="upload",
        source_url=None,
        languages="en",
    )
    db.replace_pages(multi_id, [
        (1, "text", "Page one. The scarlet lighthouse stands above the quiet harbor."),
        (2, "text", "Page two. Night boats pass between the stone piers."),
        (3, "text", "Page three. Annual maintenance of the lens is scheduled for March."),
    ])
    db.close()


@pytest.fixture(scope="module")
def app_url(tmp_path_factory):
    import uvicorn

    root = tmp_path_factory.mktemp("mobile")
    settings = Settings(
        data_dir=root / "data",
        hf_token="",
        dataset_repo="",
        admin_emails="shot@folio.test",
        dev_mode=True,
    )
    _seed(settings)
    app = create_app(settings)
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    import urllib.request

    url = f"http://127.0.0.1:{port}"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=1) as response:
                if response.status == 200:
                    break
        except Exception:
            time.sleep(0.15)
    else:
        raise RuntimeError("mobile fixture server did not start")
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def _overflow(page) -> int:
    return page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )


def _drag_up(page, x: float, y: float) -> None:
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, max(30, y - 480), steps=15)
    page.mouse.up()


def _scroll_window(page, engine: str, x: float, y: float) -> int:
    """Return the new scroll offset. Mobile WebKit exposes taps, not drags or wheels."""
    before = page.evaluate("() => window.scrollY")
    if engine == "chromium":
        _drag_up(page, x, y)
        page.wait_for_timeout(100)
        after = page.evaluate("() => window.scrollY")
        if after <= before + 20:
            page.mouse.wheel(0, 800)
            page.wait_for_timeout(150)
            after = page.evaluate("() => window.scrollY")
        return after
    page.locator("html").focus()
    for _ in range(4):
        page.keyboard.press("PageDown")
    page.wait_for_timeout(150)
    after = page.evaluate("() => window.scrollY")
    if after <= before + 20:
        for _ in range(20):
            page.keyboard.press("ArrowDown")
        page.wait_for_timeout(100)
        after = page.evaluate("() => window.scrollY")
    return after


def _contexts(playwright, browser_name: str):
    devices = playwright.devices
    wanted = []
    if browser_name == "webkit":
        for name in (
            "iPhone SE (3rd gen)",
            "iPhone 13",
            "iPhone 14 Pro",
            "iPhone 15 Pro Max",
            "iPad (gen 7)",
            "iPad (gen 7) landscape",
        ):
            if name not in devices:
                pytest.fail(f"Playwright is missing {name}")
            wanted.append((name, dict(devices[name])))
        if "iPhone 14 Pro" in devices:
            crios = dict(devices["iPhone 14 Pro"])
            crios["user_agent"] = CRIOS_UA
            wanted.append(("iPhone 14 Pro CriOS", crios))
        elif "iPhone 13" in devices:
            crios = dict(devices["iPhone 13"])
            crios["user_agent"] = CRIOS_UA
            wanted.append(("iPhone 13 CriOS", crios))
    else:
        for name in ("Pixel 7", "Pixel 5", "Galaxy S9+"):
            if name in devices:
                wanted.append((name, dict(devices[name])))
                break
        else:
            pytest.fail("Playwright is missing an Android phone descriptor")
        wanted.append((
            "desktop",
            {"viewport": {"width": 1280, "height": 800}, "has_touch": False, "is_mobile": False},
        ))
    return wanted


def _assert_no_overflow(page, label: str) -> None:
    delta = _overflow(page)
    assert delta <= 1, f"{label} horizontal overflow {delta}px"


def _open(page, url: str) -> None:
    page.goto(url, wait_until="networkidle")
    page.wait_for_timeout(400)


@pytest.fixture(scope="module")
def playwright_browsers():
    try:
        manager = sync_playwright().start()
    except Exception as exc:
        pytest.skip(f"Playwright could not start: {exc}")
    launched = {}
    try:
        try:
            launched["webkit"] = manager.webkit.launch()
        except Exception as exc:
            pytest.skip(f"WebKit browser is not installed: {exc}")
        try:
            launched["chromium"] = manager.chromium.launch()
        except Exception as exc:
            pytest.skip(f"Chromium browser is not installed: {exc}")
        yield manager, launched
    finally:
        for browser in launched.values():
            browser.close()
        manager.stop()


def _header_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const name = document.getElementById('viewer-name');
          const close = document.getElementById('viewer-close');
          const open = document.getElementById('viewer-open');
          const bar = document.querySelector('.viewer-bar');
          const box = (el) => {
            const rect = el.getBoundingClientRect();
            return { top: rect.top, bottom: rect.bottom, height: rect.height, left: rect.left, right: rect.right };
          };
          return {
            label: document.getElementById('viewer-page').textContent,
            whiteSpace: getComputedStyle(name).whiteSpace,
            name: box(name),
            close: box(close),
            open: box(open),
            barHeight: bar.getBoundingClientRect().height,
          };
        }"""
    )


def _assert_compact_header(page, label: str) -> None:
    metrics = _header_metrics(page)
    assert metrics["label"] == label, metrics["label"]
    assert metrics["whiteSpace"] == "nowrap"
    assert metrics["name"]["height"] < 32, metrics
    assert metrics["close"]["height"] < 56 and metrics["open"]["height"] < 56, metrics
    assert abs(metrics["close"]["top"] - metrics["open"]["top"]) < 6, metrics
    assert metrics["name"]["left"] >= metrics["close"]["right"] - 2, metrics
    assert metrics["name"]["right"] <= metrics["open"]["left"] + 2, metrics
    assert metrics["barHeight"] < 88, metrics


def _scroll_viewer_to(page, number: int) -> None:
    page.evaluate(
        """(number) => {
          document.getElementById('viewer-page-' + number).scrollIntoView({ block: 'start' });
        }""",
        number,
    )
    page.wait_for_timeout(250)


def _check_page_indicator(page, base: str, shots: Path | None) -> None:
    _open(page, base + "/?lang=en&motion=0#library")
    card = page.locator("#library-grid .doc-row", has_text="Grade_5_band")
    button = card.locator(".pill-btn")
    button.evaluate("el => el.scrollIntoView({ block: 'center' })")
    button.click()
    page.wait_for_function(
        """() => {
          const img = document.querySelector('#viewer-page-1 img');
          return img && img.complete && img.naturalWidth > 80;
        }""",
        timeout=20000,
    )
    page.wait_for_timeout(200)
    _assert_compact_header(page, "Page 1 of 4")
    if shots is not None:
        page.screenshot(path=str(shots / "webkit_iphone13_viewer_page1.png"))
    _scroll_viewer_to(page, 2)
    page.wait_for_function("() => document.getElementById('viewer-page').textContent === 'Page 2 of 4'")
    _assert_compact_header(page, "Page 2 of 4")
    if shots is not None:
        page.screenshot(path=str(shots / "webkit_iphone13_viewer_page2.png"))
    page.locator("#viewer-close").click()
    page.wait_for_selector("#viewer", state="hidden")
    _open(page, base + "/?lang=en&motion=0&q=zebraquartz")
    page.wait_for_selector(".result .snippet")
    page.locator(".result .snippet", has_text="zebraquartz").click()
    page.wait_for_selector("#viewer-page-2")
    page.wait_for_timeout(300)
    assert page.locator("#viewer-page").inner_text() == "Page 2 of 4"
    page.locator("#viewer-close").click()


def _open_viewer_and_check(page, base: str, shots: Path) -> None:
    _open(page, base + "/?lang=en&motion=0#library")
    card = page.locator("#library-grid .doc-row", has_text="multi-page-notes.pdf")
    button = card.locator(".pill-btn")
    button.evaluate("el => el.scrollIntoView({ block: 'center' })")
    button.click()
    page.wait_for_function(
        """() => {
          const img = document.querySelector('#viewer-page-1 img');
          return img && img.complete && img.naturalWidth > 120;
        }""",
        timeout=20000,
    )
    pixels = page.evaluate(
        """() => {
          const img = document.querySelector('#viewer-page-1 img');
          const canvas = document.createElement('canvas');
          canvas.width = img.naturalWidth;
          canvas.height = img.naturalHeight;
          const context = canvas.getContext('2d');
          context.drawImage(img, 0, 0);
          const data = context.getImageData(0, 0, canvas.width, canvas.height).data;
          let ink = 0;
          for (let i = 0; i < data.length; i += 64) {
            if (data[i] < 230 || data[i + 1] < 230 || data[i + 2] < 230) ink += 1;
          }
          return { width: canvas.width, height: canvas.height, ink };
        }"""
    )
    assert pixels["width"] > 200 and pixels["height"] > 200, pixels
    assert pixels["ink"] > 8, pixels
    host = page.locator("#viewer-pages")
    box = host.bounding_box()
    assert box is not None
    before = page.evaluate("() => document.getElementById('viewer-pages').scrollTop")
    page.locator("#viewer-pages").focus()
    for _ in range(3):
        page.keyboard.press("PageDown")
    page.wait_for_timeout(200)
    after = page.evaluate("() => document.getElementById('viewer-pages').scrollTop")
    if after <= before + 20:
        for _ in range(25):
            page.keyboard.press("ArrowDown")
        page.wait_for_timeout(150)
        after = page.evaluate("() => document.getElementById('viewer-pages').scrollTop")
    assert after > before + 20, f"viewer did not scroll ({before} -> {after})"
    _assert_no_overflow(page, "viewer open")
    assert "CriOS" in page.evaluate("() => navigator.userAgent")
    page.screenshot(path=str(shots / "webkit_iphone_viewer.png"))
    page.locator("#viewer-close").click()
    page.wait_for_selector("#viewer", state="hidden")


def _shoot_app(page, base: str, prefix: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.evaluate(
        """async () => {
          const me = await fetch('/api/auth/me').then((res) => res.json());
          if (me.user) return;
          const signup = await fetch('/api/auth/signup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: 'shot@folio.test', password: 'password-123', display_name: 'Shot' }),
          }).then((res) => res.json());
          if (signup.dev_link) {
            const token = new URL(signup.dev_link).searchParams.get('verify');
            await fetch('/api/auth/verify', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ token }),
            });
          }
          await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: 'shot@folio.test', password: 'password-123' }),
          });
        }"""
    )
    for lang, tag in (("en", ""), ("th", "_th")):
        _open(page, base + f"/?lang={lang}&motion=0")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_home.png"))
        _open(page, base + f"/?lang={lang}&motion=0#library")
        page.wait_for_selector("#screen-library.is-on .doc-row")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_groups.png"))
        page.locator("#library-grid .pill-btn").first.click()
        page.wait_for_selector("#viewer:not([hidden]) img")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_viewer.png"))
        page.locator("#viewer-close").click()
        page.wait_for_selector("#viewer", state="hidden")
        _open(page, base + f"/?lang={lang}&motion=0#upload")
        page.wait_for_selector("#screen-account.is-on")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_account.png"))
        if lang == "en":
            page.evaluate("async () => { await fetch('/api/auth/logout', { method: 'POST' }); }")
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#show-signup")
            page.locator("#show-signup").click()
            page.screenshot(path=str(SHOTS / f"{prefix}_signup.png"))
            _open(page, base + "/?lang=th&motion=0#upload")
            page.locator("#show-signup").click()
            page.screenshot(path=str(SHOTS / f"{prefix}_th_signup.png"))
            page.evaluate(
                """async () => {
                  await fetch('/api/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ email: 'shot@folio.test', password: 'password-123' }),
                  });
                }"""
            )
        _open(page, base + f"/?lang={lang}&motion=0#account")
        page.wait_for_selector("#admin-panel:not([hidden])")
        page.locator("#admin-tab-users").click()
        page.locator("#admin-users .admin-row").first.wait_for()
        page.locator("#admin-users-title").evaluate("el => el.scrollIntoView({ block: 'start' })")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_admin_users.png"))
        page.locator("#admin-tab-logs").click()
        page.locator("#admin-logs .badge").first.wait_for()
        page.locator("#admin-logs-title").evaluate("el => el.scrollIntoView({ block: 'start' })")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_admin_logs.png"))
        page.locator("#admin-tab-stats").click()
        page.wait_for_selector("#admin-panel-stats:not([hidden]) .chart")
        page.locator("#admin-stats-title").evaluate("el => el.scrollIntoView({ block: 'start' })")
        page.screenshot(path=str(SHOTS / f"{prefix}{tag}_admin_stats.png"))
        _assert_no_overflow(page, prefix + " " + lang)


def test_mobile_pages_do_not_overflow_and_library_scrolls(app_url, playwright_browsers):
    playwright, browsers = playwright_browsers
    views = {
        "library": "/?lang=en&motion=0#library",
        "library-th": "/?lang=th&motion=0#library",
        "search": "/?lang=en&motion=0",
        "upload": "/?lang=en&motion=0#upload",
    }
    scrolled = False
    shot = False
    for engine in ("webkit", "chromium"):
        for name, options in _contexts(playwright, engine):
            options = dict(options)
            options.setdefault("locale", "en-US")
            context = browsers[engine].new_context(**options)
            page = context.new_page()
            try:
                for view, path in views.items():
                    _open(page, app_url + path)
                    if view.startswith("library"):
                        page.wait_for_selector("#library-grid .doc-title")
                    elif view == "upload":
                        page.wait_for_selector("#screen-account.is-on #login-form")
                    else:
                        page.wait_for_selector("#screen-search.is-on")
                    _assert_no_overflow(page, f"{engine} {name} {view}")
                _open(page, app_url + "/?lang=en&motion=0#library")
                page.wait_for_selector("#library-grid .doc-row")
                tall = page.evaluate("() => document.documentElement.scrollHeight > window.innerHeight + 240")
                assert tall, f"{engine} {name} library is not tall enough to scroll"
                box = page.locator("#library-grid").bounding_box()
                assert box is not None
                touch_action = page.eval_on_selector("#hero-track", "el => getComputedStyle(el).touchAction")
                assert "pan-y" in touch_action or touch_action == "auto", touch_action
                before = page.evaluate("() => window.scrollY")
                after = _scroll_window(
                    page,
                    engine,
                    box["x"] + max(8, box["width"] - 12),
                    box["y"] + min(box["height"] / 2, 280),
                )
                assert after > before + 20, f"{engine} {name} vertical scroll stuck at {after}"
                _assert_no_overflow(page, f"{engine} {name} library scrolled")
                names = page.locator(".cover-name").all_inner_texts()
                assert any("Grade_5_band" in item for item in names)
                assert any("Annotated_Sheet_Music" in item for item in names)
                for card in page.locator("#library-grid .doc-row").all()[:4]:
                    card_box = card.bounding_box()
                    title = card.locator(".cover-name").bounding_box()
                    assert card_box and title
                    assert title["x"] + title["width"] <= card_box["x"] + card_box["width"] + 1
                if engine == "webkit" and name == "iPad (gen 7)":
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    _open(page, app_url + "/?lang=en&motion=0")
                    dock = page.locator("#dock").bounding_box()
                    assert dock is not None and dock["width"] <= 490
                    assert dock["y"] > page.viewport_size["height"] * 0.7
                    page.screenshot(path=str(SHOTS / "ipad_home.png"))
                    _assert_no_overflow(page, "iPad home")
                if name == "desktop":
                    _open(page, app_url + "/?lang=en&motion=0")
                    layout = page.evaluate(
                        """() => {
                          const hero = document.querySelector('.hero-banner').getBoundingClientRect();
                          const shell = document.querySelector('.shell').getBoundingClientRect();
                          const dock = document.querySelector('#dock').getBoundingClientRect();
                          const slide = document.querySelector('.hero-slide').getBoundingClientRect();
                          return { hero: hero.width, shell: shell.width, dockTop: dock.top, slide: slide.height };
                        }"""
                    )
                    assert layout["hero"] >= layout["shell"] - 2, layout
                    assert layout["dockTop"] < 40, layout
                    assert layout["slide"] <= 322, layout
                if (engine == "webkit" and name == "iPhone 13") or (engine == "chromium" and name in {"desktop", "Pixel 7"}):
                    prefix = "webkit_iphone13" if name == "iPhone 13" else "pixel" if name == "Pixel 7" else "desktop"
                    _shoot_app(page, app_url, prefix)
                if engine == "webkit" and name in {"iPhone 13", "iPhone SE (3rd gen)"}:
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    _check_page_indicator(page, app_url, SHOTS if name == "iPhone 13" else None)
                if engine == "webkit" and "CriOS" in name and not shot:
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    page.evaluate("() => window.scrollTo(0, 0)")
                    page.wait_for_timeout(200)
                    page.screenshot(path=str(SHOTS / "webkit_iphone_library_top.png"))
                    page.evaluate("() => window.scrollTo(0, 900)")
                    page.wait_for_timeout(200)
                    page.screenshot(path=str(SHOTS / "webkit_iphone_library_scrolled.png"))
                    _open(page, app_url + "/?lang=en&motion=0")
                    page.screenshot(path=str(SHOTS / "webkit_iphone_search.png"))
                    _assert_no_overflow(page, "webkit CriOS search shot")
                    _open_viewer_and_check(page, app_url, SHOTS)
                    shot = True
                scrolled = True
            finally:
                context.close()
    assert scrolled and shot
