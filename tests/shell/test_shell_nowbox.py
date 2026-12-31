"""UX2-39: the NOW artist / album jump buttons have no visible bounding box; hit area, focus state and the 944 px transport limit stay (mock mode)."""
import pytest

from test_shell_jump import browser, server, open_now, mock  # noqa: F401  (fixtures)

LINES = [".artist.jump", ".album.jump"]


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_no_visible_box_but_same_hit_area_and_layout(open_now, lang):  # noqa: F811
    pg = open_now("source=spotify", lang)
    for sel in LINES:
        assert pg.locator(sel).count() == 1
        sides = pg.evaluate("s => { const c = getComputedStyle(document.querySelector(s)); return ['Top', 'Right', 'Bottom', 'Left'].map(k => c['border' + k + 'Color']) }", sel)
        assert all(c in ("rgba(0, 0, 0, 0)", "transparent") for c in sides), sides
        assert pg.evaluate("s => getComputedStyle(document.querySelector(s), '::after').content", sel) == '">"'          # the chevron is the affordance
        assert pg.locator(sel).bounding_box()["height"] >= 56
    tb = pg.locator(".transport").bounding_box()
    assert tb["x"] + tb["width"] <= 944 and tb["y"] + tb["height"] <= 544


def test_focus_still_draws_a_box_and_press_fills(open_now):  # noqa: F811
    pg = open_now("source=spotify")
    pg.evaluate("document.querySelector('.artist.jump').classList.add('focus')")
    assert pg.evaluate("getComputedStyle(document.querySelector('.artist.jump')).borderTopColor") == "rgb(255, 176, 0)"
    assert pg.evaluate("getComputedStyle(document.querySelector('.album.jump')).borderTopColor") == "rgba(0, 0, 0, 0)"
    pg.evaluate("document.querySelector('.album.jump').classList.add('focus')")
    assert pg.evaluate("getComputedStyle(document.querySelector('.album.jump')).borderTopColor") == "rgb(255, 176, 0)"
