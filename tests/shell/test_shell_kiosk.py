"""Kiosk hardening in the shell: every text input switches off spellcheck, autofill and auto-capitalisation (static check of the sources)."""
import re
from pathlib import Path

SHELL = Path(__file__).resolve().parents[2] / "shell"
CREATE = re.compile(r"""h\(\s*['"](?:input|textarea)['"]|<(?:input|textarea)\b|createElement\(\s*['"](?:input|textarea)['"]""")


def creations():
    for f in sorted(SHELL.rglob("*.js")) + sorted(SHELL.glob("*.html")):
        lines = f.read_text().splitlines()
        for n, line in enumerate(lines):
            if CREATE.search(line):
                yield f"{f.relative_to(SHELL)}:{n + 1}", " ".join(lines[n:n + 3])    # the attributes may wrap onto the next line


def test_there_are_inputs():
    assert len(list(creations())) >= 7


def test_every_input_has_the_kiosk_attributes():
    bad = []
    for where, text in creations():
        if "type: 'range'" in text or "type: 'checkbox'" in text:
            continue
        cap = re.search(r"autocapitalize: '(\w+)'", text)
        if not ("spellcheck: 'false'" in text and "autocomplete: 'off'" in text and cap and cap.group(1) in ("off", "none", "characters")):
            bad.append(where)
    assert not bad, f"inputs without spellcheck=false / autocomplete=off / autocapitalize: {bad}"
