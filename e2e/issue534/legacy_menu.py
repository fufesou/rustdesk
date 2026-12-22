"""Operate the 1.2.3 and 1.4.2 Flutter menus on the isolated X11 display."""

import csv
import re
import subprocess
import time


BLUE = bytes.fromhex("2C8CFF")
WHITE = bytes.fromhex("FFFFFF")
TOP_EDGE = re.compile(b"(?:" + WHITE + b"){14,22}")
ICON_BORDER = ((-10, 8), (10, 8), (0, 16), (0, 20))
ICON_CENTER = 10
MENU_ROW_HEIGHT = 32
SCALE = 2
TIMEOUT = 15
POLL_SECONDS = 0.25


def display_button(pixels, width):
    # Both releases use the same 32px assets/display.svg. Match its white
    # frame and stand on a blue background independently of toolbar position.
    def color(index):
        start = index * len(BLUE)
        return pixels[start:start + len(BLUE)]

    for span in TOP_EDGE.finditer(pixels):
        center = (span.start() + span.end()) // (2 * len(BLUE))
        if color(center + ICON_CENTER * width) != BLUE:
            continue
        if all(color(center + dx + dy * width) == WHITE for dx, dy in ICON_BORDER):
            y, x = divmod(center, width)
            return x, y + ICON_CENTER
    return None


def mute_row(width):
    # Keep the image and all recognized text in memory on this runner.
    frame = subprocess.check_output(
        ["import", "-silent", "-window", "root", "-resize", f"{100 * SCALE}%", "png:-"],
        timeout=TIMEOUT,
    )
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "tsv"], input=frame,
        timeout=TIMEOUT, capture_output=True, check=True,
    )
    rows = csv.DictReader(result.stdout.decode().splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE)
    # toolbarDisplayToggle puts Mute immediately below Show quality monitor
    # in both releases. The longer label remains legible beside a checkbox.
    matches = [r for r in rows if re.sub("[^a-z]", "", r["text"].casefold()) == "monitor"]
    if not matches:
        return None
    match, = matches
    scale = int.from_bytes(frame[16:20], "big") / width
    x = (int(match["left"]) - int(match["width"])) / scale
    y = (int(match["top"]) + int(match["height"]) / 2) / scale
    return round(x), round(y) + MENU_ROW_HEIGHT


def wait_and_click(label, locate, command):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        point = locate()
        if point:
            x, y = point
            command("xdotool", "mousemove", str(x), str(y))
            time.sleep(POLL_SECONDS)
            command("xdotool", "click", "1")
            return
    raise TimeoutError(f"Missing {label} in the legacy session")


def toggle_mute(command):
    width, _ = map(int, command("xdotool", "getdisplaygeometry").split())

    def toolbar():
        pixels = subprocess.check_output(
            ["import", "-silent", "-window", "root", "-depth", "8", "rgb:-"], timeout=TIMEOUT,
        )
        return display_button(pixels, width)

    wait_and_click("Display Settings", toolbar, command)
    wait_and_click("Mute", lambda: mute_row(width), command)
