"""Test helper: launching a browser for the shell tests (tests/shell, tests/e2e). Imported via pytest.ini pythonpath."""
import os
import shutil

import pytest


def launch_chromium(p):
    """Playwright's own Chromium if installed, else $AMBER_CHROME, else a system Chrome/Chromium."""
    try:
        return p.chromium.launch()
    except Exception as first:
        exe = os.environ.get("AMBER_CHROME") or next(
            (w for n in ("google-chrome", "chromium", "chromium-browser") if (w := shutil.which(n))), None)
        if not exe:
            pytest.skip(f"chromium unavailable: {first}")
        try:
            return p.chromium.launch(executable_path=exe)
        except Exception as e:
            pytest.skip(f"chromium unavailable: {e}")
