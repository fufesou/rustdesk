"""Verify the browser's native CSS cursor for the candidate Web raster."""

from dataclasses import dataclass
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
<style>button { position: absolute; top: 100px; width: 100px; height: 100px; }</style>
<button id="straight" style="left: 100px">Straight alpha</button>
<button id="linux-native" style="left: 240px">Linux native</button>
<button id="linux-shrunk" style="left: 380px">Linux shrunk</button>
<script defer src="fixture.js"></script>
"""
PIXEL_TOLERANCE = 1
COMPILE_SECONDS = 120
BROWSER_STOP_SECONDS = 10
NO_WINDOWS = 1


@dataclass(frozen=True, kw_only=True)
class CursorCase:
    point: tuple
    size: tuple
    hotspot: tuple
    pixels: tuple


# XFixes returns premultiplied RGB for the cursor provided by Chromium.
CASES = {
    "straight": CursorCase(point=(137, 137), size=(3, 1), hotspot=(2, 0),
                           pixels=((127, 127, 127, 127), (30, 15, 8, 96), (0, 0, 0, 0))),
    "linux-native": CursorCase(point=(277, 137), size=(2, 2), hotspot=(1, 1),
                               pixels=((126, 126, 126, 126), (121, 121, 121, 131), (9, 9, 9, 246), (0, 0, 0, 254))),
    "linux-shrunk": CursorCase(point=(417, 137), size=(1, 1), hotspot=(0, 0),
                               pixels=((64, 64, 64, 189),)),
}


def check_browser(directory):
    browser = subprocess.Popen([
        "google-chrome", "--no-first-run", "--no-default-browser-check",
        "--disable-background-networking", "--force-device-scale-factor=1",
        f"--user-data-dir={directory / 'chrome'}", "--kiosk", (directory / "index.html").as_uri(),
    ], start_new_session=True)
    try:
        wait_for("Chromium did not open the cursor fixture", lambda: "PR 80 CSS cursor fixture" in window_names())
        return {name: check_cursor(name, case) for name, case in CASES.items()}
    finally:
        browser.terminate()
        browser.wait(timeout=BROWSER_STOP_SECONDS)
        wait_for("Chromium workers are still using the test profile",
                 lambda: not browser_workers_active(browser.pid), timeout=BROWSER_STOP_SECONDS)


def browser_workers_active(process_group):
    table = run("ps", "-e", "-o", "pgid=,stat=", capture_output=True, text=True).stdout
    return any(group == str(process_group) and not state.startswith("Z")
               for group, state in (line.split() for line in table.splitlines()))


def check_cursor(name, case):
    display = os.environ["DISPLAY"]

    def read_css_cursor():
        run("xdotool", "mousemove", *map(str, case.point))
        cursor = cursor_image(display)
        return cursor if cursor.image.size == case.size and cursor.pointer == case.point else None

    cursor = wait_for(f"Chromium did not install the {case.size} CSS cursor for {name}", read_css_cursor)
    measured = tuple(cursor.image.getdata())
    assert cursor.hotspot == case.hotspot, f"{name}: Chromium hotspot {cursor.hotspot}, expected {case.hotspot}"
    assert all(abs(value - expected) <= PIXEL_TOLERANCE
               for sample, pixel in zip(measured, case.pixels) for value, expected in zip(sample, pixel)), (name, measured)
    run("xdotool", "click", "1")
    x, y = case.point
    wait_for(f"Chromium did not receive the click on {name} at {case.point}",
             lambda: f"PR 80 click {name} {x},{y}" in window_names())
    return {"cursor": cursor.evidence(), "pixels": measured, "click": case.point}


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
