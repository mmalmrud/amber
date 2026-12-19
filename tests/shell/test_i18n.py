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
    pg.locator(".sysmenu .row").nth(2).click()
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
    tab(page, "sys"); page.locator(".sysmenu .row").nth(1).click(); settle(page, 300); page.locator(".dvrow").nth(1).click(); check("device")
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
    tab(pg, "sys"); pg.locator(".sysmenu .row").nth(1).click(); settle(pg, 300); pg.locator(".dvrow").nth(1).click(); at("device")
    tab(pg, "sys"); pg.locator(".sysmenu .row").nth(3).click(); settle(pg, 300); at("network")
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
    page.keyboard.press("Shift")                                                    # the next user action clears the error state
    page.evaluate("import('/js/store.js').then(m => m.store.event('notice', { text: 'USB AUDIO CODEC CONNECTED' }))")  # repeats the status chip: not shown
    settle(page, 150)
    assert page.locator("#note").is_hidden()
    tab(page, "now")
    now = page.inner_text(".now .info")
    assert "BLUE IN GREEN" in now and "MILES DAVIS" in now and "KIND OF BLUE" in now          # title, artist and album stay as they are
    assert page.evaluate("import('/js/i18n.js').then(m => m.tr('Some Unknown Backend Text'))") == "Some Unknown Backend Text"


def test_language_is_in_display_settings_and_shows_native_names(page):
    page.evaluate("document.querySelector('[data-tab=sys]').click()")
    settle(page, 350)
    page.locator(".sysmenu .row").nth(2).click()
    settle(page, 350)
    first = page.locator("#view .stack .row").first
    assert "LANGUAGE" in first.inner_text() and "ENGLISH" in first.inner_text()
    set_language(page, "sv")
    assert "SVENSKA" in page.locator("[data-key='display.language']").inner_text()


# ------------------------------------------------------------------------------------------------ missing translations, found by running the panel
NAMES = {"SPOTIFY", "YOUTUBE", "BLUETOOTH", "NAS", "USB", "MPV", "DB", "HZ", "DSP", "EQ", "DLNA", "SMB", "NFS", "SAMBA", "HDMI", "WI-FI", "LAN", "VU", "AMBER", "SOLOIST",
         "CAMILLADSP", "MPD", "FILESERVER", "MINIDLNA", "OK", "N/A", "KHZ", "MS", "GPIO", "IP", "DHCP", "PSK", "SSID", "A2DP", "AVRCP", "TV", "L", "R", "LOUDNESS"}


def real_misses(pg):
    """Texts the panel asked for in Swedish that have no entry: names, numbers, and mixed case text (music metadata, names the user typed) are not counted."""
    got = pg.evaluate("import('/js/i18n.js').then(m => ({ t: [...m.misses.t], tr: [...m.misses.tr] }))")
    out = set()
    for k in got["t"] + got["tr"]:
        words = re.findall(r"[A-ZÅÄÖa-zåäö]{2,}", re.sub(r"\{\w+\}", "", k))
        if not words or (k != k.upper() and k in got["tr"] and k not in got["t"] and re.search("[a-z]", k)):
            continue                                     # a number, or text from the music library
        if all(w.upper() in NAMES for w in words):
            continue
        out.add(k)
    return sorted(out)


def fail_note(pg, cmd, args=None, err=None):
    """Run a command that the mock refuses, through the same ctx.fail the screens use; return the top bar text."""
    pg.evaluate("([c, a, e]) => { const x = window.__amber; (e ? Promise.reject(Object.assign(new Error(e.message), e)) : x.cmd(c, a)).catch(x.fail); }", [cmd, args or {}, err])
    settle(pg, 120)
    return pg.inner_text("#note")


def test_command_error_carries_its_template():
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from amber.backend.controller import CommandError
    e = CommandError("seconds must be {lo}..{hi}", lo=5, hi=9)
    assert str(e) == "seconds must be 5..9" and e.key == "seconds must be {lo}..{hi}" and e.params == {"lo": "5", "hi": "9"}
    e = CommandError("unknown preset {name}", name=repr("X"))
    assert str(e) == "unknown preset 'X'"
    assert str(CommandError("NO SUCH USB INPUT")) == "NO SUCH USB INPUT" and CommandError("NO SUCH USB INPUT").params == {}


def command_error_keys() -> set:
    """Every English message a CommandError can be raised with (static template, both branches of a conditional)."""
    import ast
    out = set()
    for f in glob.glob(str(ROOT / "src/amber/backend/*.py")):
        for n in ast.walk(ast.parse(Path(f).read_text())):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "CommandError" and n.args:
                a = n.args[0]
                for c in ([a.body, a.orelse] if isinstance(a, ast.IfExp) else [a]):
                    if isinstance(c, ast.Constant) and isinstance(c.value, str):
                        out.add(c.value)
                    elif ast.unparse(c) != "str(e)":
                        raise AssertionError(f"{Path(f).name}:{n.lineno}: CommandError({ast.unparse(c)}): use a static template with params")
    return out


# CommandError(str(e)) passes the message of a module error through (QueueError, MpdError, UpdateError, SpotifyApiError, BrowseError, NasError, RcError ...).
# The shell translates it by matching the finished text against the table (placeholders as patterns), so every literal or f-string message those classes
# raise needs an entry (compared case-insensitively, placeholder names ignored). Computed messages (str(e), explain(out), ...) cannot be checked here.
MODULE_ERRORS = {"QueueError", "MpdError", "UpdateError", "FavouritesError", "SpotifyApiError", "NotSignedIn", "NeedsReauth", "DlnaError", "NasError", "YoutubeError",
                 "BrowseError", "RcError", "UsbInError", "NetworkError"}


def _message_templates(a):
    """The English templates in the first argument of a raise: a literal, an f-string (placeholders become {}), a `.strip()` of one, both branches of a
    conditional, and the literal head of a `"PREFIX: " + computed` concatenation (returned as ("prefix", head) so the check accepts "PREFIX" or "PREFIX: {}")."""
    import ast
    if isinstance(a, ast.Call) and isinstance(a.func, ast.Attribute) and a.func.attr == "strip":
        return _message_templates(a.func.value)
    if isinstance(a, ast.IfExp):
        return _message_templates(a.body) + _message_templates(a.orelse)
    if isinstance(a, ast.Constant) and isinstance(a.value, str):
        return [a.value]
    if isinstance(a, ast.JoinedStr):
        return ["".join(v.value if isinstance(v, ast.Constant) else "{}" for v in a.values)]
    if isinstance(a, ast.BinOp) and isinstance(a.op, ast.Add):
        left = a.left
        while isinstance(left, ast.BinOp):
            left = left.left
        if isinstance(left, ast.Constant) and isinstance(left.value, str):
            return [("prefix", left.value)]
    return []


def module_error_texts() -> list:
    import ast
    out = []
    for f in glob.glob(str(ROOT / "src/amber/backend/*.py")):
        if f.endswith("mpd_fake.py"):                                  # the test double of MPD
            continue
        for n in ast.walk(ast.parse(Path(f).read_text())):
            if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and getattr(n.exc.func, "id", getattr(n.exc.func, "attr", "")) in MODULE_ERRORS and n.exc.args:
                out += _message_templates(n.exc.args[0])
    return out


def test_message_templates_see_concatenations_and_stripped_fstrings():
    import ast
    t = lambda src: _message_templates(ast.parse(src, mode="eval").body)  # noqa: E731
    assert t('"A: " + x.upper()') == [("prefix", "A: ")]
    assert t('f"token ({s}): {e}".strip()') == ["token ({}): {}"]
    assert t('"a" if x else "b"') == ["a", "b"]


def test_passed_through_module_errors_have_swedish_entries():
    norm = lambda k: re.sub(r"\{\w*\}", "{}", k).upper()  # noqa: E731
    have = {norm(k) for k, _ in pairs()}
    missing = []
    for m in module_error_texts():
        if isinstance(m, tuple):                                       # "PREFIX: " + computed: the prefix alone, or "PREFIX: {}", has an entry
            head = m[1]
            ok = norm(head.rstrip().rstrip(":")) in have or norm(head.rstrip() + " {}") in have
        else:
            ok = norm(m) in have
        if not ok:
            missing.append(m if isinstance(m, str) else m[1] + "...")
    assert not missing, "module error texts without a Swedish entry:\n" + "\n".join(sorted(set(missing)))


def test_every_command_error_has_a_swedish_entry():
    missing = sorted(command_error_keys() - {k for k, _ in pairs()})
    assert not missing, "CommandError texts without a Swedish entry:\n" + "\n".join(missing)


def test_swedish_panel_has_no_untranslated_text(page):
    set_language(page, "sv")
    # tabs and settings
    for name in ("now", "src", "dsp", "sys"):
        tab(page, name)
    tab(page, "now"); page.click(".qbtn"); settle(page, 300); page.click(".qback")
    tab(page, "src")
    for i in range(5):
        tab(page, "src"); page.locator(".srow .edit").nth(i).click(); settle(page, 300)
    # DSP: presets in Swedish, the save and delete sheets, the crossover screen
    tab(page, "dsp")
    chips = page.evaluate("[...document.querySelectorAll('.chip')].map(c => c.textContent)")
    assert chips[:5] == ["LINJÄR", "VARM", "LJUS", "RÖST", "LÅGVOLYM"], chips
    page.click("[data-act=save]"); settle(page, 200)
    page.fill(".sfield", "EGET 1"); page.fill(".sfield", "VARM"); settle(page, 100)
    assert "INBYGGT" in page.inner_text(".smsg")
    for taken in ("LJUS", "ljus", "BRIGHT", "VARM", "WARM"):               # a built-in's stored name or its Swedish name is refused
        page.fill(".sfield", taken); settle(page, 100)
        assert "INBYGGT" in page.inner_text(".smsg"), taken
    page.fill(".sfield", "MITT"); page.click("[data-act=confirm-save]"); settle(page, 400)
    assert page.locator(".chip", has_text="MITT").count() == 1
    page.click("[data-act=delete]"); settle(page, 200)
    assert "TA BORT MITT?" in page.inner_text(".stitle") or "RADERA MITT?" in page.inner_text(".stitle")
    page.click("[data-act=confirm-delete]"); settle(page, 300)
    page.click("[data-row=crossover]"); settle(page, 300)
    # browse pages: Spotify, NAS and YouTube (the roots and the library shortcuts come from the backend)
    for row in range(3):
        tab(page, "src")
        page.locator(".srow .row").nth(row).click(); settle(page, 700)
        for _ in range(2):
            b = page.locator(".brow.br-b")
            if b.count():
                b.first.click(); settle(page, 500)
    # backend errors through ctx.fail: with and without key + params
    notes = [
        fail_note(page, "dsp.preset", {"name": "NOPE"}),
        fail_note(page, "dsp.preset_delete", {"name": "FLAT"}),
        fail_note(page, "sleep.set", {"minutes": 9999}),
        fail_note(page, "transport.seek", {"position": 3}),
        fail_note(page, "usb.play", {"device": "none"}),
        fail_note(page, "x", err={"message": "unknown source 'x'", "key": "unknown source {source}", "params": {"source": "'x'"}}),
        fail_note(page, "x", err={"message": "unknown preset 'X'", "key": "unknown preset {name}", "params": {"name": "'X'"}}),
        fail_note(page, "x", err={"message": "bluetooth.device_name: must be at most 32 characters"}),
    ]
    assert notes[5] == "FEL OKÄND KÄLLA 'X'" and notes[6] == "FEL OKÄNT FÖRVAL 'X'", notes
    assert notes[7] == "FEL BLUETOOTH.DEVICE_NAME: MÅSTE VARA HÖGST 32 TECKEN", notes
    assert all(n.startswith("FEL ") for n in notes), notes
    miss = real_misses(page)
    assert not miss, "texts without a Swedish entry on the Swedish screens:\n" + "\n".join(miss)
    assert page.errors == []


def test_swedish_browse_pages_have_no_untranslated_text(page, server):
    """The roots, library shortcuts and sections of the browse tree for NAS, Spotify and YouTube (text made by the backend)."""
    page.goto(server + "/index.html?mock=1&nas=1")
    page.wait_for_selector(".now .title", timeout=20000)
    set_language(page, "sv")
    tab(page, "src"); page.locator(".srow .row").nth(0).click(); settle(page, 800)
    seen = [page.inner_text("#view")]
    for _ in range(3):                                            # NAS > server > ARTISTER / ALBUM / MAPPAR
        b = page.locator(".brow.br-b")
        if not b.count():
            break
        b.first.click(); settle(page, 600); seen.append(page.inner_text("#view"))
    for _ in range(2):                                            # back to the server page, then into ALBUM and MAPPAR
        page.click(".bk"); settle(page, 400)
    for label in ("ALBUM", "MAPPAR"):
        page.locator(".brow", has_text=label).first.click(); settle(page, 600); seen.append(page.inner_text("#view"))
        page.click(".bk"); settle(page, 400)
    page.click(".bsearch, #view button:has-text('SÖK')"); settle(page, 300)
    page.fill(".sfield", "blue"); page.keyboard.press("Enter"); settle(page, 800); seen.append(page.inner_text("#view"))
    tab(page, "src"); page.locator(".srow .row").nth(1).click(); settle(page, 800)             # Spotify home and its library shortcuts
    seen.append(page.inner_text("#view"))
    page.locator(".brow", has_text="GILLADE").first.click(); settle(page, 600); seen.append(page.inner_text("#view"))
    tab(page, "src"); page.locator(".srow .row").nth(3).click(); settle(page, 800)             # YouTube
    settle(page, 300)                                             # YouTube opens in search mode
    page.fill(".sfield", "jazz"); page.keyboard.press("Enter"); settle(page, 1200); seen.append(page.inner_text("#view"))
    text = "\n".join(seen)
    for w in ("FOLDERS", "FROM THE LIBRARY TAGS", "PLAYLISTS", "LIKED SONGS", "ARTISTS YOU FOLLOW", "VIDEOS", "SEARCH"):
        assert w not in text, (w, text)
    assert "MAPPAR" in text and "FRÅN BIBLIOTEKETS TAGGAR" in text and "VIDEOR" in text, text
    miss = real_misses(page)
    assert not miss, "texts without a Swedish entry on the Swedish browse pages:\n" + "\n".join(miss)


DSP_OVERFLOW = """() => [...document.querySelectorAll('#view button, #view .chip, #view .lab, #view .lbl, #view .cl > div, #view .note, #view .sheet .nm, #view .smsg')]
  .filter(e => e.offsetParent !== null && e.scrollWidth > e.clientWidth)
  .map(e => (e.className || e.tagName) + ': ' + e.innerText.trim().slice(0, 40) + ' ' + e.scrollWidth + '>' + e.clientWidth)"""


def test_swedish_dsp_buttons_and_labels_do_not_overflow(page):
    set_language(page, "sv")
    tab(page, "dsp")
    assert page.inner_text(".cl > div") == "VOLYMMARGINAL 3.0 dB · AUTO", page.inner_text(".cl > div")
    assert page.inner_text("[data-act=clip-reset]") == "NOLLSTÄLL KLIPP"
    assert "AUTOMATISKT" in page.inner_text(".dsp [data-role=status]")
    assert page.locator(".cliprow").evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"      # information, not a control
    assert page.evaluate(DSP_OVERFLOW) == []
    shot(page, "sv-dsp-main")
    page.click("[data-act=save]"); settle(page, 200)
    page.fill(".sfield", "A" * 16); settle(page, 100)
    assert page.evaluate(DSP_OVERFLOW) == []
    page.fill(".sfield", ""); settle(page, 100)
    assert page.evaluate(DSP_OVERFLOW) == []
    page.fill(".sfield", "MITT"); page.click("[data-act=confirm-save]"); settle(page, 400)
    page.click("[data-act=delete]"); settle(page, 200)
    assert page.evaluate(DSP_OVERFLOW) == []
    page.click("[data-act=confirm-delete]"); settle(page, 300)
    page.click("[data-row=crossover]"); settle(page, 300)
    assert page.evaluate(DSP_OVERFLOW) == []
    shot(page, "sv-dsp-crossover")
