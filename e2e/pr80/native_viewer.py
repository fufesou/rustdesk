"""Drive a packaged Flutter viewer and measure its desktop's actual system cursor."""

import base64
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import imageio_ffmpeg
from PIL import ImageGrab

from inputs import SOURCES
from protocol import DUAL_CURSOR_ID, REPLAY_DENSITY, replay_peer
from scene import CURSOR_COLORS, HOTSPOTS, MARKERS, PORT, make_cursor, video_markers
from wire import LOOPBACK, TIMEOUT


ADDRESS = f"{LOOPBACK}:{PORT}"
LEFT_BUTTON = 1 << 3
PRESS, RELEASE = LEFT_BUTTON | 1, LEFT_BUTTON | 2
COLOR_ERROR = 18
PIXEL_ERROR = 2
POLL_SECONDS = 0.2


def configure():
    if sys.platform == "win32":
        folder = Path(os.environ["APPDATA"]) / "RustDesk" / "config"
    else:
        folder = Path.home() / "Library/Preferences/com.carriez.RustDesk"
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "RustDesk2.toml").write_text(
        "[options]\ncustom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\nenable-check-update = 'N'\n")
    (folder / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\nenable-confirm-closing-tabs = 'N'\n")
    (folder / "RustDesk_default.toml").write_text("[options]\nview_style = 'adaptive'\n")
    peers = folder / "peers"
    peers.mkdir()
    name = "base64_" + base64.b64encode(ADDRESS.encode()).decode() + ".toml"
    (peers / name).write_text("view_style = 'adaptive'\n[options]\nzoom-cursor = ''\n[info]\nplatform = 'Linux'\n")


def wait_for(description, probe):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(POLL_SECONDS)
    raise AssertionError(f"Timed out waiting for {description}")


def video_targets(screen_width):
    screen = ImageGrab.grab().convert("RGB")
    points = video_markers(screen)
    if not points:
        return None
    factor = screen_width / screen.width
    return [(round(x * factor), round(y * factor)) for x, y in points]


class Desktop:
    def __init__(self, executable):
        self.executable = executable
        self.width, self.dpr = self.command("display")
        self.unit = self.dpr if sys.platform == "win32" else 1
        print(f"Primary desktop width {self.width}, DPR {self.dpr}", flush=True)

    def command(self, *args):
        output = subprocess.check_output([self.executable, *map(str, args)], text=True, timeout=TIMEOUT)
        return tuple(map(float, output.split()))

    def cursor(self, side, hotspot, color):
        expected = tuple(round(value * self.unit) for value in (side, side, *hotspot))
        deadline = time.monotonic() + TIMEOUT
        last = None
        while time.monotonic() < deadline:
            last = self.command("cursor")
            if len(last) == 7 and last[:4] == expected and all(
                    abs(a - b) <= COLOR_ERROR for a, b in zip(last[4:], color)):
                return {"size": last[:2], "hotspot": last[2:4], "center_rgb": last[4:]}
            time.sleep(POLL_SECONDS)
        raise AssertionError(f"System cursor {last}, expected {expected}, RGB {color}")


def click(desktop, peer, target, tolerance):
    start = len(peer.mouse_events)
    desktop.command("click")
    events = wait_for("a complete remote click", lambda: button_events(peer.mouse_events[start:]))
    if [mask for mask, _, _ in events] != [PRESS, RELEASE]:
        raise AssertionError(f"Expected one press and release, received {events}")
    for _, x, y in events:
        if max(abs(x - target[0]), abs(y - target[1])) > tolerance:
            raise AssertionError(f"Click {(x, y)} missed {target} by more than {tolerance} pixels")
    return events


def button_events(events):
    buttons = [event for event in events if event[0] != 0]
    return buttons if buttons and buttons[-1][0] == RELEASE else None


def verify(desktop, peer):
    peer.connection()
    print("Authenticated loopback viewer", flush=True)
    points = wait_for("both video markers", lambda: video_targets(desktop.width))
    scale = (points[1][0] - points[0][0]) / (MARKERS[1][0][0] - MARKERS[0][0][0])
    tolerance = math.ceil(PIXEL_ERROR / scale)
    print(f"Video targets {points}, measured scale {scale:.3f}", flush=True)
    outer = make_cursor("custom32", 1)
    physical = replace(make_cursor("custom64", 1),
                       hotspot=tuple(coord * REPLAY_DENSITY for coord in outer.hotspot))
    # The legacy and physical images have different center colors.
    green, red = CURSOR_COLORS["custom64"][0], CURSOR_COLORS["custom32"][0]
    stages = [
        ("dual", lambda: peer.show_variants(outer=outer, physical=physical), 32, outer.hotspot, green),
        ("large", lambda: peer.show("custom64"), 64, HOTSPOTS["custom64"], green),
        ("small", lambda: peer.show("custom32"), 32, outer.hotspot, red),
        ("replay", lambda: peer.show_id(DUAL_CURSOR_ID), 32, outer.hotspot, green),
    ]
    results = {}
    for index, (name, send, side, hotspot, color) in enumerate(stages):
        marker = index % len(points)
        desktop.command("move", *points[marker])
        send()
        observed = desktop.cursor(side, hotspot, color)
        observed["input"] = click(desktop, peer, MARKERS[marker][0], tolerance)
        results[name] = observed
        print(name, observed, flush=True)
    return {"source": SOURCES["pr"], "platform": sys.platform, "dpr": desktop.dpr, "stages": results}


def run(binary, helper, output):
    configure()
    desktop = Desktop(helper)
    password = secrets.token_hex(16)
    with replay_peer(password, capture_mouse=True, ffmpeg=imageio_ffmpeg.get_ffmpeg_exe()) as peer:
        viewer = subprocess.Popen([binary, "--connect", ADDRESS, "--password", password], cwd=binary.parent,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            results = verify(desktop, peer)
            output.write_text(json.dumps(results, indent=2) + "\n")
        finally:
            if viewer.poll() is None:
                viewer.terminate()
                viewer.wait(timeout=TIMEOUT)
            else:
                print("Viewer launcher exited with status", viewer.returncode)


if __name__ == "__main__":
    run(*(Path(arg).resolve() for arg in sys.argv[1:]))
