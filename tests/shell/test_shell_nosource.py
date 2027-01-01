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


SRC_ACTIVE = "[...document.querySelectorAll('#view .srow.act, #view .srow .row')].filter(r => r.classList.contains('act') || r.innerText.trim().startsWith('>')).length"


def test_src_highlights_nothing_with_a_null_source_at_boot_and_after_standby_wake(server):
    import json
    from amber import settings
    snap = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "pi_boot_snapshot.json").read_text())
    snap["display"] = {"power": "on"}
    snap["now"] = {"source": None, "title": "", "artist": "", "album": "", "duration": 0, "position": 0, "updated_at": 0, "playing": False, "cover_url": None}
    payload = {"schema": settings.load_schema(), "values": settings.load_defaults()}
    sockets = []

    def on_ws(ws):
        sockets.append(ws)
        ws.send(json.dumps({"type": "state", "data": snap}))
        ws.send(json.dumps({"type": "settings", "data": payload}))
        ws.on_message(lambda m: ws.send(json.dumps({"type": "reply", "id": json.loads(m)["id"], "ok": True, "result": None})))

    def push(ws, **over):
        ws.send(json.dumps({"type": "state", "data": {**snap, **over}}))
    with pw.sync_playwright() as p:
        b = launch_chromium(p)
        pg = b.new_page(viewport={"width": 960, "height": 544})
        pg.route_web_socket("**/ws", on_ws)
        pg.goto(f"{server}/index.html?wake=0")
        pg.wait_for_function("window.__amberReady === true")
        pg.click("[data-tab=src]")
        pg.wait_for_selector("#view .srow")
        assert pg.evaluate(SRC_ACTIVE) == 0                                    # boot with a null source
        push(sockets[0], standby=True, display={"power": "off"})                # standby ...
        pg.wait_for_timeout(200)
        push(sockets[0], standby=False, display={"power": "on"})                # ... and the wake: still nothing selected, the list re-rendered
        pg.wait_for_timeout(300)
        assert pg.evaluate(SRC_ACTIVE) == 0 and pg.evaluate("document.querySelectorAll('#view .srow').length") == 5
        push(sockets[0], now={**snap["now"], "source": "nas"})                  # a real selection still marks the row
        pg.wait_for_function("document.querySelectorAll('#view .srow.act').length === 1")
        b.close()
