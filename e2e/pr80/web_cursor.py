"""Verify the browser's native CSS cursor for the candidate Web raster."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from desktop import run, wait_for
from x11 import cursor_image


PAGE = """<!doctype html>
<meta charset="utf-8">
<title>PR 80 CSS cursor fixture</title>
<button id="target" style="position: absolute; left: 100px; top: 100px;
                           width: 100px; height: 100px">Cursor target</button>
<script defer src="fixture.js"></script>
"""
POINT = (137, 137)
SIZE = (3, 1)
HOTSPOT = (2, 0)
# XFixes returns premultiplied RGB for the cursor provided by Chromium.
PIXELS = ((127, 127, 127, 127), (30, 15, 8, 96), (0, 0, 0, 0))
PIXEL_TOLERANCE = 1
COMPILE_SECONDS = 120
BROWSER_STOP_SECONDS = 10
NO_WINDOWS = 1


def check_browser(directory):
    browser = subprocess.Popen([
        "google-chrome", "--no-first-run", "--no-default-browser-check",
        "--disable-background-networking", "--force-device-scale-factor=1",
        f"--user-data-dir={directory / 'chrome'}", "--kiosk", (directory / "index.html").as_uri(),
    ])
    try:
        return check_cursor()
    finally:
        browser.terminate()
        browser.wait(timeout=BROWSER_STOP_SECONDS)


def check_cursor():
    display = os.environ["DISPLAY"]

    def read_css_cursor():
        if "PR 80 CSS cursor fixture" not in window_names():
            return None
        run("xdotool", "mousemove", *map(str, POINT))
        cursor = cursor_image(display)
        return cursor if cursor.image.size == SIZE else None

    cursor = wait_for(f"Chromium did not install the {SIZE} CSS cursor", read_css_cursor)
    measured = tuple(cursor.image.getdata())
    assert cursor.hotspot == HOTSPOT, f"Chromium hotspot {cursor.hotspot}, expected {HOTSPOT}"
    assert cursor.pointer == POINT, f"X11 pointer {cursor.pointer}, expected {POINT}"
    assert all(abs(value - expected) <= PIXEL_TOLERANCE
               for sample, pixel in zip(measured, PIXELS) for value, expected in zip(sample, pixel)), measured
    run("xdotool", "click", "1")
    x, y = POINT
    wait_for(f"Chromium did not receive the click at {POINT}", lambda: f"PR 80 click {x},{y}" in window_names())
    return {"cursor": cursor.evidence(), "pixels": measured, "click": POINT}


def window_names():
    windows = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "^PR 80 "],
                             stdout=subprocess.PIPE, text=True, timeout=BROWSER_STOP_SECONDS)
    if windows.returncode == NO_WINDOWS:
        return ""
    windows.check_returncode()
    return "\n".join(run("xdotool", "getwindowname", wid, capture_output=True, text=True).stdout
                     for wid in windows.stdout.split())


if __name__ == "__main__":
    packages = Path(sys.argv[1]).resolve() / ".dart_tool" / "package_config.json"
    fixture = Path(__file__).with_name("web_cursor_fixture.dart").resolve()
    with TemporaryDirectory(prefix="pr80-web-cursor-") as temp:
        directory = Path(temp)
        (directory / "index.html").write_text(PAGE)
        subprocess.run(["dart", "compile", "js", f"--packages={packages}", "-o",
                        directory / "fixture.js", fixture], check=True, timeout=COMPILE_SECONDS)
        print(json.dumps(check_browser(directory)))
