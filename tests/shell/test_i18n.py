"""Panel language (display.language en | sv): the Swedish table is complete (every text the code, the settings schema and the backend can
put on the panel has an entry), and in the browser (mock backend) the setting switches the whole panel live, with no English left in the
key places and nothing cut off at 960x544. Screenshots go to $AMBER_SHOTS (default: not saved)."""
import functools
import glob
import http.server
import json
import os
import re
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHELL = ROOT / "shell"

# ------------------------------------------------------------------------------------------------ the table


def sv_table() -> dict:
    """lang_sv.js -> {english: swedish}: the string literals of the object, alternating key / value (comment lines dropped)."""
    src = "\n".join(line for line in (SHELL / "js/lang_sv.js").read_text().split("\n") if not line.strip().startswith("//"))
    body = src[src.index("{"):src.rindex("}")]
    lits = [a if a or not b else b for a, b in re.findall(r"""'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)\"""", body)]
    lits = [x.replace("\\'", "'").replace('\\"', '"') for x in lits]
    assert len(lits) % 2 == 0, "odd number of strings in lang_sv.js"
    return lits  # type: ignore[return-value]


def pairs():
    lits = sv_table()
    return list(zip(lits[0::2], lits[1::2]))


KEY = re.compile(r"""(?<![\w.$])(?:t|tr|N_)\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")
# texts that are looked up with a variable (t(st), t(sub0) ...): listed here so the table cannot lose them
DYNAMIC = ["NOW", "SRC", "DSP", "SYS", "NO LINK TO AMBER · RETRYING", "NAV", "VOL", "CLIP", "DSP OFFLINE", "MUTE", "KBD", "on-screen keyboard", "ERR",
           "NOT CONNECTED", "ACTIVE", "OFF", "CONNECTED", "DISCONNECTED", "CONNECTING", "UNAVAILABLE", "UNMANAGED", "NO CABLE", "OFFLINE", "NOT PAIRED",
           "RUNNING", "STARTING", "STOPPED", "ERROR", "MAINS", "SUB", "HEADPHONES", "VU", "SPOTIFY", "YOUTUBE", "BLUETOOTH", "NAS", "STATIC", "DHCP",
           "AVAILABLE", "PLAYING", "IN USE BY ROOM CORRECTION", "VIDEO", "AUDIO", "ANOTHER DEVICE", "RECENT", "PLAYLISTS", "SAVED ALBUMS", "SEARCH"]


def code_keys() -> set:
    out = set()
    for f in glob.glob(str(SHELL / "js/**/*.js"), recursive=True):
        if f.endswith(("lang_sv.js", "i18n.js", "mock.js")):
            continue
        for m in KEY.finditer(Path(f).read_text()):
            out.add((m.group(1) if m.group(1) is not None else m.group(2)).replace("\\'", "'").replace('\\"', '"'))
    return out


def schema_keys() -> set:
    out = set()
    for k, v in json.loads((ROOT / "config/schema.json").read_text())["keys"].items():
        if v.get("ui") is False:
            continue
        if v.get("label"):
            out.add(v["label"])
        if v.get("note"):
            out.add(v["note"])
        out.update((v.get("value_labels") or {}).values())
        if v.get("type") == "enum" and not v.get("value_labels"):
            out.update(x.replace("_", " ").upper() for x in v["values"] if isinstance(x, str))
    return out


BACKEND = re.compile(r"""(?:NasError|NetworkError|RcError|UsbInError|YoutubeError|BrowseError|self\.notice|_fail|CommandError)\(\s*"((?:[^"\\{]|\\.)+)"\s*[,)]""")


def backend_keys() -> set:
    out = set()
    for f in glob.glob(str(ROOT / "src/amber/backend/*.py")):
        for m in BACKEND.finditer(Path(f).read_text()):
            k = m.group(1)
            if k == k.upper() and re.search("[A-Z]{3}", k) and not k.endswith(": "):       # upper case = meant for the panel; "SEARCH: " is a prefix
                out.add(k)
    return out


def test_swedish_table_is_well_formed():
    ps = pairs()
    keys = [k for k, _ in ps]
    assert len(keys) == len(set(keys)), "duplicate keys: " + ", ".join(sorted({k for k in keys if keys.count(k) > 1}))
    for k, v in ps:
        assert v.strip(), f"empty Swedish text for {k!r}"
        assert sorted(re.findall(r"\{\w+\}", k)) == sorted(re.findall(r"\{\w+\}", v)), f"placeholders differ: {k!r} / {v!r}"


def test_every_text_has_a_swedish_entry():
    have = {k for k, _ in pairs()}
    missing = sorted((code_keys() | schema_keys() | backend_keys() | set(DYNAMIC)) - have)
    assert not missing, f"{len(missing)} texts without a Swedish entry:\n" + "\n".join(missing)


def test_swedish_labels_are_not_the_english_ones():
    """A table entry equal to its key is allowed for names (SPOTIFY, NAS, DSP ...) but not for ordinary sentences."""
    same = [k for k, v in pairs() if k == v and len(k.split()) > 3]
    assert not same, same


def test_schema_has_the_language_setting():
    sc = json.loads((ROOT / "config/schema.json").read_text())["keys"]["display.language"]
    assert sc["values"] == ["en", "sv"] and sc["value_labels"] == {"en": "ENGLISH", "sv": "SVENSKA"} and sc["apply"] == "live"
    assert json.loads((ROOT / "config/defaults.json").read_text())["display"]["language"] == "en"


# ------------------------------------------------------------------------------------------------ in the browser
pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402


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


@pytest.fixture()
def page(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1&outputs=extra")
    pg.wait_for_selector(".now .title", timeout=20000)
    yield pg
    pg.close()


def settle(pg, ms=400):
    pg.wait_for_timeout(ms)


def tab(pg, name):
    pg.click(f"[data-tab={name}]")
    settle(pg, 350)


def set_language(pg, value):
    """Through the panel itself: SYS > DISPLAY & IDLE > the language row (its ENGLISH | SVENSKA segments)."""
    pg.evaluate("document.querySelector('[data-tab=sys]').click()")
    settle(pg, 350)
    pg.locator(".sysmenu .row").nth(4).click()
    settle(pg, 350)
    row = pg.locator("[data-key='display.language']")
    row.locator(f"[data-val={value}]").click()                # segmented ENGLISH | SVENSKA
    settle(pg)


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(d) / f"{name}.png"))


# words that must not show on a Swedish screen (English words that are not names or music metadata)
ENGLISH = re.compile(r"\b(NOW|PLAYING|SOURCE|SETTINGS|BACK|CANCEL|SAVE|DELETE|REMOVE|NOTHING|QUEUE|NETWORK|DISPLAY|OUTPUT|OUTPUTS|UPDATE|AVAILABLE|CONNECTED|"
                     r"DISCONNECT|SCAN|IDLE|BRIGHTNESS|MOTION|SCANLINES|GLOW|DEVICES|DEVICE|REBOOT|RESTART|SEARCH|PLAY|LOADING|ERR|FAILED|"
                     r"VOLUME|PRESET|HEADPHONE|HEADPHONES|CORRECTION|WIZARD|APPLY|PICK|EDIT|OFFLINE|NEVER|MUTE|SIGN|TURN|ENTER|THE|AND|FOR|YOUR|TAP)\b")


def leftovers(text):
    return sorted(set(ENGLISH.findall(text)))


def test_language_switches_live_and_back(page):
    assert page.inner_text("[data-tab=now]") == "NOW"
    set_language(page, "sv")
    assert [page.inner_text(f"[data-tab={t}]") for t in ("now", "src", "dsp", "sys")] == ["SPELAS NU", "KÄLLA", "TON", "SYSTEM"]
    assert "SKÄRM & VILA" in page.inner_text("#view")           # the page we are on was re-rendered in place
    assert page.evaluate("document.documentElement.lang") == "sv" and page.evaluate("localStorage.getItem('amber.lang')") == "sv"
    set_language(page, "en")
    assert page.inner_text("[data-tab=now]") == "NOW" and page.inner_text("[data-tab=sys]") == "SYS"
    assert "DISPLAY & IDLE" in page.inner_text("#view")
    assert page.errors == []


def test_swedish_screens_have_no_english_leftovers(page):
    set_language(page, "sv")
    seen = {}

    def check(name):
        settle(page, 300)
        shot(page, "sv-" + name)
        text = page.evaluate("""() => [...document.querySelectorAll('#tabs button, #status span, #view button, #view .lab, #view .row > span, #view .row small, #view .note, #view .subhead .title, #view .stitle, #view .bcenter, #view .crumb, #view .bsec, #view .bnote, #view .lbl')]
            .filter(e => e.offsetParent !== null && !e.closest('.mq, .cover, .qcur') ).map(e => e.innerText).join('\\n')""")
        seen[name] = leftovers(text.upper())

    tab(page, "now"); check("now")
    page.click(".qbtn"); check("queue"); page.click(".qback")
    tab(page, "src"); check("src")
    for i in range(5):
        tab(page, "src"); page.locator(".srow .edit").nth(i).click(); check(f"src-edit{i}")
    tab(page, "src"); page.locator(".srow .row").nth(2).click(); settle(page, 500); check("bt")
    tab(page, "src"); page.locator(".srow .row").nth(1).click(); settle(page, 700); check("spotify-browse")
    tab(page, "dsp"); check("dsp")
    page.click("[data-act=save]"); check("dsp-save"); page.locator(".sbtn").first.click()
    tab(page, "dsp"); page.click("[data-row=crossover]"); check("dsp-crossover")
    tab(page, "sys"); check("sys")
    for i in range(page.locator(".sysmenu .row").count()):
        tab(page, "sys"); page.locator(".sysmenu .row").nth(i).click(); settle(page, 400); check(f"sys{i}")
    tab(page, "sys"); page.locator(".sysmenu .row").nth(2).click(); settle(page, 300); page.locator(".dvrow").nth(1).click(); check("device")
    bad = {k: v for k, v in seen.items() if v}
    assert not bad, f"English left on Swedish screens: {bad}"
    assert page.errors == []


# elements that must never be cut off: tabs, the main buttons, titles, the status chips
CUT = """() => [...document.querySelectorAll('#tabs .tab, #kbd, #view .btn.big, #view .sbtn, #view .edit, #view .subhead .title, #view .stitle .nm, #view .crumb, #status > span, #view .abanner .atx')]
  .filter(e => e.offsetParent !== null && e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)
  .map(e => (e.id || e.className || e.tagName) + ': ' + e.innerText.trim().slice(0, 40) + ' ' + e.scrollWidth + '>' + e.clientWidth)
  .concat([...document.querySelectorAll('#view .btn, #view .sbtn')]                                   // text clipped inside any button
    .filter(b => b.offsetParent !== null && b.clientWidth > 0 && b.scrollWidth > b.clientWidth + 1)
    .map(b => 'clipped button: ' + b.innerText.trim().slice(0, 30)))
  .concat([...document.querySelectorAll('#view .row .seg .btn')]                                      // segmented buttons must sit inside their row
    .filter(b => { const r = b.closest('.row').getBoundingClientRect(), q = b.getBoundingClientRect(); return q.top < r.top + 1 || q.bottom > r.bottom - 1 || q.left < r.left || q.right > r.right; })
    .map(b => 'button outside its row: ' + b.innerText.trim().slice(0, 30)))"""
# label text of a setting row that is shown with an ellipsis (the English table has a few of those too)
ELLIPSIS = "() => [...document.querySelectorAll('#view .row .lbl')].filter(e => e.offsetParent !== null && e.scrollWidth > e.clientWidth + 1).length"


def walk(pg, mark):
    """Visit the screens and return {screen: (cut elements, ellipsised labels)}."""
    res = {}

    def at(name):
        settle(pg, 300)
        shot(pg, f"{mark}-{name}")
        res[name] = (pg.evaluate(CUT), pg.evaluate(ELLIPSIS))

    tab(pg, "now"); at("now")
    if pg.locator(".qbtn").is_visible():                     # (a Bluetooth source, selected by an earlier walk, has no queue)
        pg.click(".qbtn"); at("queue"); pg.click(".qback")
    tab(pg, "src"); at("src")
    for i in range(5):
        tab(pg, "src"); pg.locator(".srow .edit").nth(i).click(); at(f"src-edit{i}")
    tab(pg, "src"); pg.locator(".srow .row").nth(2).click(); settle(pg, 500); at("bt")
    tab(pg, "dsp"); at("dsp"); pg.click("[data-row=crossover]"); at("dsp-crossover")
    tab(pg, "sys"); at("sys")
    for i in range(pg.locator(".sysmenu .row").count()):
        tab(pg, "sys"); pg.locator(".sysmenu .row").nth(i).click(); settle(pg, 400); at(f"sys{i}")
    tab(pg, "sys"); pg.locator(".sysmenu .row").nth(2).click(); settle(pg, 300); pg.locator(".dvrow").nth(1).click(); at("device")
    tab(pg, "sys"); pg.locator(".sysmenu .row").nth(5).click(); settle(pg, 300); at("network")
    pg.click("[data-act=ipconfig]") if pg.locator("[data-act=ipconfig]").count() else None
    settle(pg, 300); at("network-sheet")
    return res


def test_swedish_layout_fits_960x544(page):
    en = walk(page, "en")
    set_language(page, "sv")
    sv = walk(page, "sv")
    cut = {k: v[0] for k, v in sv.items() if v[0]}
    assert not cut, f"cut off in Swedish: {cut}"
    worse = {k: (en[k][1], v[1]) for k, v in sv.items() if k in en and v[1] > en[k][1]}
    assert not worse, f"more ellipsised setting labels in Swedish than in English (english, swedish): {worse}"
    assert page.errors == []


def test_backend_texts_are_translated_and_music_metadata_is_not(page):
    set_language(page, "sv")
    page.evaluate("import('/js/store.js').then(m => m.store.event('notice', { text: 'SPOTIFY IS PLAYING ON KITCHEN', key: 'SPOTIFY IS PLAYING ON {device}', params: { device: 'KITCHEN' } }))")
    settle(page, 150)
    assert page.inner_text("#note") == "SPOTIFY SPELAR PÅ KITCHEN"
    page.evaluate("import('/js/store.js').then(m => m.store.event('notice', { text: 'NO PHONE CONNECTED' }))")        # no key: matched by text
    settle(page, 150)
    assert page.inner_text("#note") == "INGEN TELEFON ANSLUTEN"
    page.evaluate("import('/js/store.js').then(m => m.store.event('notice', { text: 'USB AUDIO CODEC CONNECTED' }))")  # a pattern entry ({name} CONNECTED)
    settle(page, 150)
    assert page.inner_text("#note") == "USB AUDIO CODEC ANSLUTEN"
    tab(page, "now")
    now = page.inner_text(".now .info")
    assert "BLUE IN GREEN" in now and "MILES DAVIS" in now and "KIND OF BLUE" in now          # title, artist and album stay as they are
    assert page.evaluate("import('/js/i18n.js').then(m => m.tr('Some Unknown Backend Text'))") == "Some Unknown Backend Text"


def test_language_is_in_display_settings_and_shows_native_names(page):
    page.evaluate("document.querySelector('[data-tab=sys]').click()")
    settle(page, 350)
    page.locator(".sysmenu .row").nth(4).click()
    settle(page, 350)
    first = page.locator("#view .stack .row").first
    assert "LANGUAGE" in first.inner_text() and "ENGLISH" in first.inner_text()
    set_language(page, "sv")
    assert "SVENSKA" in page.locator("[data-key='display.language']").inner_text()
