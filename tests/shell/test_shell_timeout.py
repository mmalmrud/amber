"""A command that gets no answer never shows a bare 'timeout': the top bar says in plain words what did not answer (EN + SV)."""
import functools
import http.server
import re
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = Path(__file__).resolve().parents[2] / ".claude" / "screens" / "timeout"


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SHELL))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = launch_chromium(p)
        yield b
        b.close()


MAP = [
    ("browse.search", {"source": "spotify", "q": "x"}, "SPOTIFY DID NOT ANSWER", "SPOTIFY SVARADE INTE"),
    ("browse.open", {"path": "spotify:home"}, "SPOTIFY DID NOT ANSWER", "SPOTIFY SVARADE INTE"),
    ("browse.search", {"source": "youtube", "q": "x"}, "YOUTUBE DID NOT ANSWER", "YOUTUBE SVARADE INTE"),
    ("browse.open", {"path": "nas:srv"}, "NAS DID NOT ANSWER", "NAS SVARADE INTE"),
    ("nas.rescan", {}, "NAS DID NOT ANSWER", "NAS SVARADE INTE"),
    ("net.scan", {}, "NETWORK DID NOT ANSWER", "NÄTVERKET SVARADE INTE"),
    ("bt.pair_start", {}, "BLUETOOTH DID NOT ANSWER", "BLUETOOTH SVARADE INTE"),
    ("volume.set", {"db": -30}, "AMBER DID NOT ANSWER IN TIME", "AMBER SVARADE INTE I TID"),
]


@pytest.mark.parametrize("lang", ["en", "sv"])
@pytest.mark.parametrize("cmd,args,en,sv", MAP)
def test_timeout_message(browser, server, lang, cmd, args, en, sv):
    ctx = browser.new_context(viewport={"width": 960, "height": 544})
    pg = ctx.new_page()
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.evaluate("import('/js/i18n.js').then(m => m.setLang(%r))" % lang)
    pg.evaluate("([c]) => { window.amberMock.dev.timeout = c; }", [cmd])
    pg.evaluate("async ([c, a]) => { try { await window.__amber.cmd(c, a); } catch (e) { window.__amber.fail(e); } }", [cmd, args])
    txt = pg.inner_text("body")
    want = en if lang == "en" else sv
    assert want in txt.upper()
    assert not re.search(r"timeout|timed out", txt, re.I)
    if cmd == "browse.search" and args["source"] == "spotify":
        SHOTS.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(SHOTS / f"timeout-{lang}.png"))
    ctx.close()
