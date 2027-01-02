"""UX2-43: the kiosk never shows a mouse pointer: an invisible xcursor theme for sway and Chromium from the first frame, cursor:none from the first paint."""
import struct
from pathlib import Path

from amber.installer import __main__ as main_mod
from amber.installer import system_files

from installer_helpers import REAL_REPO

ROOT = Path(REAL_REPO)


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def test_blank_cursor_file_is_a_valid_transparent_xcursor():
    b = system_files.blank_cursor()
    magic, hdr, ver, ntoc = struct.unpack("<4s3I", b[:16])
    assert magic == b"Xcur" and hdr == 16 and ntoc == 1
    ctype, subtype, pos = struct.unpack("<3I", b[16:28])
    assert ctype == 0xFFFD0002 and pos == 28
    size, t2, sub2, v, w, h, xh, yh, delay = struct.unpack("<9I", b[pos:pos + 36])
    assert (size, t2, sub2, w, h) == (36, ctype, subtype, 1, 1)
    assert b[pos + 36:] == b"\x00\x00\x00\x00" and len(b) == pos + 40          # one ARGB pixel, alpha 0


def test_installer_writes_the_theme_and_is_idempotent(env, capsys):
    run(env.make(), capsys)
    theme = env.root / "home/pi/.icons/amber-blank"
    assert "amber-blank" in (theme / "index.theme").read_text()
    for name in ("left_ptr", "default", "pointer", "text"):
        assert (theme / "cursors" / name).read_bytes() == system_files.blank_cursor()
    rc, second = run(env.make(), capsys)
    assert rc == 0 and "changed" not in second and "would change" not in second


def test_sway_and_chromium_use_the_blank_theme():
    sway = (ROOT / "system/home/.config/sway/config").read_text()
    assert "seat * xcursor_theme amber-blank" in sway and "seat * hide_cursor" in sway
    assert "XCURSOR_THEME=amber-blank" in (ROOT / "system/home/.config/amber/chromium.sh").read_text()


def test_cursor_none_from_the_first_paint():
    html = (ROOT / "shell/index.html").read_text()
    head = html[:html.index("</head>")]
    assert "cursor:none" in head.split("<style>")[1].split("</style>")[0]             # the inline style, before any stylesheet or script
    assert "cursor:none" in (ROOT / "shell/css/base.css").read_text()
