"""UX2-37: the choices of an APPLY sub-menu have no bounding box; the buttons are aligned with RETURN / APPLY below (mock mode, 960x544)."""
import pytest

from test_shell_apply_menu import browser, server, new_page, open_key  # noqa: F401  (fixtures)


@pytest.fixture()
def page(browser, server):  # noqa: F811
    pg = new_page(browser, server)
    yield pg
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("key", ["audio.output_bits", "audio.dither", "audio.resampler"])
@pytest.mark.parametrize("lang", ["en", "sv"])
def test_choices_row_has_no_box_and_aligns_with_the_buttons_below(page, key, lang):
    if lang == "sv":
        page.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        page.wait_for_timeout(400)
    open_key(page, key)
    row = page.locator("[data-role=choices]")
    assert page.evaluate("e => { const c = getComputedStyle(e); return ['Top', 'Right', 'Bottom', 'Left'].map(s => parseFloat(c['border' + s + 'Width'])) }", row.element_handle()) == [0, 0, 0, 0]
    btns = page.locator("[data-role=choices] .btn")
    boxes = [btns.nth(i).bounding_box() for i in range(btns.count())]
    ret, ok = page.locator("[data-act=apply-return]").bounding_box(), page.locator("[data-act=apply-go]").bounding_box()
    assert abs(boxes[0]["x"] - ret["x"]) <= 1 and abs(boxes[-1]["x"] + boxes[-1]["width"] - (ok["x"] + ok["width"])) <= 1
    assert all(b["height"] >= 56 for b in boxes)                                      # touch target
    assert all(abs(boxes[i + 1]["x"] - (boxes[i]["x"] + boxes[i]["width"]) - 8) <= 1 for i in range(len(boxes) - 1))
    assert page.locator("[data-role=choices] .btn.on").count() == 1                   # the selected state stays


def test_choice_is_reachable_and_pickable_by_touch(page):
    open_key(page, "audio.dither")
    page.click("[data-role=choices] [data-val=shaped]")
    assert page.locator("[data-role=choices] .btn.on").get_attribute("data-val") == "shaped"
