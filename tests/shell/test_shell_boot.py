"""Boot robustness of the shell: the inline watchdog in index.html (failed module, startup exception, no first render: log to /api/log,
reload with backoff, no reload once ready) and rendering of boot-time snapshots (the real one captured on the Pi, and stripped variants)."""
import copy
import functools
import http.server
import json
import threading
import time
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "pi_boot_snapshot.json"


class Site:
    """Serves shell/ plus POST /api/log (recorded) and GET /api/state. `override[path]` = list of (status, body) served once each, in order."""

    def __init__(self):
        self.logs, self.hits, self.override = [], {}, {}
        site = self

        class H(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a, **k):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                site.logs.append(json.loads(body))
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                path = self.path.split("?")[0]
                site.hits[path] = site.hits.get(path, 0) + 1
                if path == "/api/state":
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                q = site.override.get(path)
                if q:
                    status, body = q.pop(0)
                    self.send_response(status)
                    self.send_header("content-type", "text/javascript")
                    self.end_headers()
                    self.wfile.write(body.encode())
                    return
                super().do_GET()

            def end_headers(self):
                self.send_header("cache-control", "no-store")
                super().end_headers()
        handler = functools.partial(H, directory=str(SHELL))
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"


@pytest.fixture()
def site():
    s = Site()
    yield s
    s.srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = launch_chromium(p)
        yield b
        b.close()


# init script: record the long timers the watchdog sets (the reload backoff) and let a test shorten the 20 s no-render timeout
SPY = """
window.__timers = [];
const st = window.setTimeout;
window.setTimeout = function (f, ms, ...a) { if (ms >= 900) window.__timers.push(ms); return st.call(window, f, window.__fast && ms === 20000 ? 1200 : ms, ...a); };
"""


def new_page(browser, tries=None, fast=False):
    ctx = browser.new_context(viewport={"width": 960, "height": 544})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.add_init_script(SPY)
    if fast:
        pg.add_init_script("window.__fast = true;")
    if tries is not None:
        pg.add_init_script(f"if (!sessionStorage.getItem('amber.bootTries')) sessionStorage.setItem('amber.bootTries', '{tries}');")
    return pg


def wait_ready(pg):
    pg.wait_for_selector(".now .title")
    assert pg.evaluate("window.__amberReady") is True


def test_healthy_boot_sets_ready_and_logs_nothing(browser, site):
    pg = new_page(browser)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)
    time.sleep(1.2)
    assert site.logs == [] and pg.evaluate("sessionStorage.getItem('amber.bootTries')") == "0"
    pg.context.close()


def test_failed_module_is_logged_then_reloaded(browser, site):
    site.override["/js/store.js"] = [(500, "nope")]                     # one transient failure in the module graph
    pg = new_page(browser)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)                                                       # after the reload the page comes up
    assert site.hits["/index.html"] == 2
    assert len(site.logs) == 1 and site.logs[0]["kind"] == "boot" and site.logs[0]["why"] == "load-error" and "store.js" in site.logs[0]["detail"]
    assert site.logs[0]["attempt"] == 1
    pg.context.close()


def test_startup_exception_is_logged_then_reloaded(browser, site):
    site.override["/js/screens/now.js"] = [(200, "export const createNow = () => { throw new Error('boom at startup'); };")]
    pg = new_page(browser)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)
    assert site.hits["/index.html"] == 2
    assert [x["why"] for x in site.logs] == ["error"] and "boom at startup" in site.logs[0]["detail"]
    pg.context.close()


def test_unhandled_rejection_at_startup_is_logged_then_reloaded(browser, site):
    site.override["/js/screens/dsp.js"] = [(200, "Promise.reject(new Error('async boom')); export const createDsp = () => { throw 1; };")]
    pg = new_page(browser)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)
    assert site.hits["/index.html"] == 2
    assert site.logs and site.logs[0]["why"] in ("rejection", "error")
    pg.context.close()


def test_no_first_render_times_out_and_reloads(browser, site):
    site.override["/js/main.js"] = [(200, "await new Promise(() => {});")]        # the app never gets ready; no error either
    pg = new_page(browser, fast=True)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)
    assert site.hits["/index.html"] == 2
    assert [x["why"] for x in site.logs] == ["timeout"]
    pg.context.close()


def test_reload_backoff_grows_and_is_capped(browser, site):
    for tries, expect in ((0, 1000), (2, 4000), (12, 30000)):
        site.override["/js/store.js"] = [(500, "nope")] * 5
        site.logs.clear()
        pg = new_page(browser, tries=tries)
        pg.goto(f"{site.url}/index.html?mock=1")
        pg.wait_for_function("window.__timers.length > 0 && window.__timers.some(t => t >= 1000)")
        assert pg.evaluate("window.__timers").count(expect) == 1, (tries, pg.evaluate("window.__timers"))
        assert pg.evaluate("+sessionStorage.getItem('amber.bootTries')") == tries + 1
        assert len(site.logs) == 1 and site.logs[0]["attempt"] == tries + 1
        pg.context.close()


def test_errors_after_ready_do_not_reload(browser, site):
    pg = new_page(browser)
    pg.goto(f"{site.url}/index.html?mock=1")
    wait_ready(pg)
    pg.evaluate("() => { setTimeout(() => { throw new Error('late'); }, 0); setTimeout(() => { Promise.reject(new Error('late2')); }, 0); }")
    time.sleep(1.5)
    assert site.hits["/index.html"] == 1 and site.logs == []
    pg.context.close()


# ---- boot snapshots ----
def snapshot_variants():
    real = json.loads(FIXTURE.read_text())
    out = {"pi-real": real}
    v = copy.deepcopy(real)
    v["services"] = {"camilladsp": False, "mpd": False, "bluetooth": False, "spotify": False, "spotify_paired": False}
    v["spotify"].update(signed_in=False, display_name=None, auth="none", engine={"installed": False, "enabled": False})
    v["network"] = {"available": True, "wifi": {"present": True, "state": "disconnected", "enabled": True}, "ethernet": {"present": True, "connected": False}, "known": []}
    v["bluetooth"] = {"available": False, "pairing": {"active": False, "until": None}, "devices": [], "connected": False, "playing": False}
    v["display"] = {"power": "on"}
    v["devices"] = []
    out["services-down"] = v
    v = copy.deepcopy(real)
    for k in ("network", "bluetooth", "nas", "youtube", "usb", "update", "roomcorr", "devices", "hardware", "display"):
        v.pop(k)
    v["spotify"].pop("engine")
    v["services"].pop("spotify_paired")
    out["optional-keys-missing"] = v
    v = copy.deepcopy(real)
    v["network"] = {"available": False}
    v["now"] = {"source": None, "title": "", "artist": "", "album": "", "duration": 0, "position": 0, "updated_at": 0, "playing": False, "cover_url": None}
    out["offline-no-source"] = v
    return out


def serve_ws(pg, snap):
    """Stand in for the backend's /ws: the snapshot and the settings go out on connect, every command gets an error reply (nothing is behind it)."""
    from amber import settings
    payload = {"schema": settings.load_schema(), "values": settings.load_defaults()}

    def on_ws(ws):
        ws.send(json.dumps({"type": "state", "data": snap}))
        ws.send(json.dumps({"type": "settings", "data": payload}))
        ws.on_message(lambda m: ws.send(json.dumps({"type": "reply", "id": json.loads(m)["id"], "ok": False, "error": "no backend"})))
    pg.route_web_socket("**/ws", on_ws)


@pytest.mark.parametrize("name", list(snapshot_variants()))
def test_boot_snapshot_renders_every_tab(browser, site, name):
    snap = snapshot_variants()[name]
    pg = new_page(browser)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    serve_ws(pg, snap)
    pg.goto(f"{site.url}/index.html?wake=0")
    pg.wait_for_function("window.__amberReady === true")
    expect = "WIFI 51%" if name == "pi-real" else "OFFLINE"
    pg.wait_for_function("e => document.getElementById('st-net').textContent === e", arg=expect)
    assert pg.is_hidden("#nolink")
    for tab in ("src", "dsp", "sys", "now"):
        pg.click(f"[data-tab={tab}]")
        pg.wait_for_selector("#view > *")
        assert pg.evaluate(f"document.querySelector('[data-tab={tab}]').classList.contains('active')")
        assert pg.inner_text("#view").strip() != "" or tab == "now"
    assert errors == [], errors
    assert site.logs == [] and pg.evaluate("sessionStorage.getItem('amber.bootTries')") == "0"
    pg.context.close()
