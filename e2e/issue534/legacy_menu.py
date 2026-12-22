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
MENU_WORDS = {"mute", "quality", "monitor", "codec", "keyboard", "display", "settings",
              "refresh", "scaled", "original", "adaptive", "control", "actions", "cursor"}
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
    rows = list(csv.DictReader(result.stdout.decode().splitlines(), delimiter="\t"))
    labels = [re.sub("[^a-z]", "", row["text"].casefold()) for row in rows]
    matches = [row for row, label in zip(rows, labels) if label == "mute"]
    if not matches:
        print("Menu markers", sorted(MENU_WORDS.intersection(labels)), flush=True)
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
    wait_and_click("Mute", mute_label, command)
