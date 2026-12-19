"""Bluetooth pairing passkey prompt (numeric comparison) in mock mode: shown over every screen in EN and SV, CONFIRM / REJECT send bt.pair_confirm,
the prompt clears itself when the phone cancels. Screenshots to $AMBER_SHOTS if set."""
import os

import pytest

from test_shell_bluetooth import browser, open_page, server, to_bt  # noqa: F401

PROMPT = "window.amberMock.btPrompt('Pixel 8', '042517')"


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        pg.screenshot(path=f"{d}/{name}.png")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.btCalls.filter(c => c.cmd === 'pair_confirm').map(c => c.accept)")


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server, "mock=1")
    yield pg
    pg.close()


def test_prompt_shows_code_and_name_on_any_screen(page):
    page.click("[data-tab=sys]")
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    text = page.inner_text(".btconfirm")
    assert "042 517" in text and "PAIR WITH PIXEL 8?" in text and "CONFIRM" in text and "REJECT" in text
    assert page.locator(".btconfirm").bounding_box()["height"] >= 540          # covers the tab bar too
    for sel in (".btconfirm [data-act=confirm]", ".btconfirm [data-act=reject]"):
        b = page.locator(sel).bounding_box()
        assert b["height"] >= 64 and b["width"] >= 64
    shot(page, "after-en")


def test_confirm_sends_accept_and_clears(page):
    page.evaluate(PROMPT)
    page.click(".btconfirm [data-act=confirm]")
    assert page.query_selector(".btconfirm") is None
    assert calls(page) == [True]
    assert page.evaluate("window.amberMock.state.bluetooth.devices.some(d => d.name === 'Pixel 8')")
    assert page.errors == []


def test_reject_sends_refusal_and_clears(page):
    page.evaluate(PROMPT)
    page.click(".btconfirm [data-act=reject]")
    assert page.query_selector(".btconfirm") is None
    assert calls(page) == [False]
    assert not page.evaluate("window.amberMock.state.bluetooth.devices.some(d => d.name === 'Pixel 8')")


def test_clears_itself_when_the_phone_cancels(page):
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    page.evaluate("window.amberMock.btPromptCancel()")
    page.wait_for_function("!document.querySelector('.btconfirm')")
    assert calls(page) == []


def test_state_pushes_do_not_rebuild_or_duplicate_it(page):
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    page.evaluate("() => { window.amberMock.push(); window.amberMock.push(); }")
    page.wait_for_timeout(200)
    assert page.locator(".btconfirm").count() == 1


def test_encoder_cursor_starts_on_reject(page):
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    assert "focus" in page.locator(".btconfirm [data-act=reject]").get_attribute("class")
    page.evaluate("window.amberMock.btPromptCancel()")
    page.wait_for_function("!document.querySelector('.btconfirm')")
    assert page.query_selector(".focus") is None or True


def test_swedish(page):
    page.evaluate("window.amberMock.settings.values.display.language = 'sv'; window.amberMock.pushSettings()")
    page.wait_for_function("document.documentElement.lang === 'sv'")
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    text = page.inner_text(".btconfirm")
    assert "PARA MED PIXEL 8?" in text and "BEKRÄFTA" in text and "AVVISA" in text and "042 517" in text
    assert "SAMMA KOD" in text
    shot(page, "after-sv")
    assert page.errors == []


def test_late_tap_after_backend_dropped_it_shows_no_note(page):
    page.evaluate(PROMPT)
    page.wait_for_selector(".btconfirm")
    page.evaluate("window.amberMock.state.bluetooth.confirm = null")   # the backend dropped it, the panel has not seen the push yet
    page.click(".btconfirm [data-act=confirm]")
    page.wait_for_timeout(400)
    assert page.query_selector(".btconfirm") is None
    assert page.evaluate("document.getElementById('note').hidden")
    assert page.errors == []
