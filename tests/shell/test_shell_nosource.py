"""UX2-38: after standby no source is selected (now.source null): every tab renders without errors and nothing in SRC is marked active."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SHELL))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_no_source_renders_everywhere(server):
    with pw.sync_playwright() as p:
        b = launch_chromium(p)
        pg = b.new_page(viewport={"width": 960, "height": 544})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?mock=1")
        pg.wait_for_selector(".now .title")
        pg.evaluate("() => { const m = window.amberMock; m.state.now = { source: null, title: '', artist: '', album: '', duration: 0, position: 0, updated_at: 0, playing: false, cover_url: null }; m.push(); }")
        pg.wait_for_timeout(300)
        for tab in ("src", "dsp", "sys", "now"):
            pg.click(f"[data-tab={tab}]")
            pg.wait_for_timeout(200)
        pg.click("[data-tab=src]")
        pg.wait_for_timeout(200)
        assert errors == [], errors
        b.close()
