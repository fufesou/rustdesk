"""Operate the 1.2.3 and 1.4.2 Flutter menus on the isolated X11 display."""

import csv
import re
import subprocess
import time


BUTTON_SIZE = 32
BUTTON_MARGIN = {"1.2.3": 3, "1.4.2": 2}
BLUE = bytes.fromhex("2C8CFF")
SOLID_SPAN = re.compile(b"(?:" + re.escape(BLUE) + b"){16,32}")
SCALE = 2
TIMEOUT = 15
POLL_SECONDS = 0.25


def display_button(pixels, width, margin):
    # remote_toolbar.dart orders Pin, Control, Display and Keyboard on one screen.
    stride = BUTTON_SIZE + 2 * margin
    rows = {}
    for span in SOLID_SPAN.finditer(pixels):
        center = (span.start() + span.end()) // (2 * len(BLUE))
        y, x = divmod(center, width)
        row = rows.setdefault(y, set())
        row.add(x)
        if all(x - stride * index in row for index in range(1, 4)):
            return x - stride, y + BUTTON_SIZE // 2
    return None


def mute_label():
    # Keep the image and all recognized text in memory on this runner.
    frame = subprocess.check_output(
        ["import", "-silent", "-window", "root", "-resize", f"{100 * SCALE}%", "png:-"],
        timeout=TIMEOUT,
    )
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "tsv"], input=frame,
        timeout=TIMEOUT, capture_output=True, check=True,
    )
    rows = csv.DictReader(result.stdout.decode().splitlines(), delimiter="\t")
    matches = [r for r in rows if r["text"].strip().casefold() == "mute"]
    if not matches:
        return None
    match, = matches
    x = int(match["left"]) + int(match["width"]) // 2
    y = int(match["top"]) + int(match["height"]) // 2
    return x // SCALE, y // SCALE


def wait_and_click(label, locate, command):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        point = locate()
        if point:
            x, y = point
            command("xdotool", "mousemove", str(x), str(y), "click", "1")
            return
    raise TimeoutError(f"Missing {label} in the legacy session")


def toggle_mute(version, command):
    width, _ = map(int, command("xdotool", "getdisplaygeometry").split())

    def toolbar():
        pixels = subprocess.check_output(
            ["import", "-silent", "-window", "root", "-depth", "8", "rgb:-"], timeout=TIMEOUT,
        )
        return display_button(pixels, width, BUTTON_MARGIN[version])

    wait_and_click("Display Settings", toolbar, command)
    wait_and_click("Mute", mute_label, command)
