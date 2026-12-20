"""Drive a packaged Flutter viewer and measure its desktop's actual system cursor."""

import base64
from dataclasses import replace
from io import BytesIO
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import imageio_ffmpeg
from PIL import Image, ImageCms, ImageGrab

from inputs import SOURCES
from protocol import DUAL_CURSOR_ID, REPLAY_DENSITY, check_click, cursor_data, replay_peer
from scene import ARROW, ARROW_FILL, CURSOR_COLORS, HOTSPOTS, MARKERS, PORT, color_bounds, make_cursor, video_markers
from wire import LOOPBACK, TIMEOUT


ADDRESS = f"{LOOPBACK}:{PORT}"
COLOR_ERROR = 18
PIXEL_ERROR = 2
POLL_SECONDS = 0.2
VIEW = os.environ["PR80_VIEW"]
ZOOM = os.environ["PR80_ZOOM"] == "on"
CUSTOM_PERCENT = 75
ARROW_ID = 80005
PLAIN_POINT = (520, 190)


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
    style = "custom" if VIEW == "custom75" else VIEW
    zoom = "Y" if ZOOM else ""
    if style != "custom":
        (folder / "RustDesk_default.toml").write_text(f"[options]\nview_style = '{style}'\n")
    peers = folder / "peers"
    peers.mkdir()
    name = "base64_" + base64.b64encode(ADDRESS.encode()).decode() + ".toml"
    (peers / name).write_text(f"view_style = '{style}'\n[options]\nzoom-cursor = '{zoom}'\n"
                              f"[ui_flutter]\ncustom_scale_percent = '{CUSTOM_PERCENT}'\n[info]\nplatform = 'Linux'\n")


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
    # macOS screenshots can be tagged with a wide-gamut display profile.
    if profile := screen.info.get("icc_profile"):
        screen = ImageCms.profileToProfile(screen, ImageCms.ImageCmsProfile(BytesIO(profile)),
                                           ImageCms.createProfile("sRGB"))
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
        if sys.platform == "win32":
            print("Initial desktop cursor", self.command("cursor"), flush=True)

    def command(self, *args):
        # A new console can take focus from the viewer on a hosted Windows desktop.
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        output = subprocess.check_output([self.executable, *map(str, args)], text=True,
                                         timeout=TIMEOUT, creationflags=flags)
        if output.startswith(("hidden ", "monochrome ")):
            return (output.strip(),)
        return tuple(map(float, output.split()))

    def cursor(self, side, hotspot, color):
        expected = tuple(value * self.unit for value in (side, side, *hotspot))
        # Marker centers and scaled hotspots are quantized independently.
        tolerance = PIXEL_ERROR if ZOOM and VIEW != "original" else 0
        deadline = time.monotonic() + TIMEOUT
        last = None
        while time.monotonic() < deadline:
            last = self.command("cursor")
            if (len(last) == 7 and all(abs(a - b) <= tolerance for a, b in zip(last[:4], expected))
                    and (color is None or all(abs(a - b) <= COLOR_ERROR for a, b in zip(last[4:], color)))):
                return {"size": last[:2], "hotspot": last[2:4], "center_rgb": last[4:]}
            time.sleep(POLL_SECONDS)
        raise AssertionError(f"System cursor {last}, expected {expected}, RGB {color}")


def capture(desktop, point, name):
    path = Path("evidence") / f"{name}.png"
    if sys.platform == "win32":
        desktop.command("capture", path)
    else:
        x, y = point
        subprocess.run(["/usr/sbin/screencapture", "-x", "-C", f"-R{x - 96},{y - 80},256,192", path],
                       check=True, timeout=TIMEOUT)
    return path


def capture_arrow(desktop, peer, marker, *, scale, factor):
    source = make_cursor(ARROW, REPLAY_DENSITY)
    point = tuple(round(p + (dest - start) * scale)
                  for p, dest, start in zip(marker, PLAIN_POINT, MARKERS[0][0]))
    peer.connection().send(cursor_data=cursor_data(ARROW_ID, source, REPLAY_DENSITY))
    desktop.command("move", *point)
    tip = tuple(value * factor for value in source.hotspot)
    actual = desktop.cursor(source.image.width * factor, tip, None)
    # The arrow center can be transparent. Check the visible fill in the capture instead.
    path = capture(desktop, point, ARROW)
    with Image.open(path) as photo:
        rgb = photo.convert("RGB")
        if not color_bounds(rgb, ARROW_FILL, COLOR_ERROR) or any(
                color_bounds(rgb, color, COLOR_ERROR) for _, color in MARKERS):
            raise AssertionError("Expected the white pointer alone on the video background")
    return dict(actual, source=source.evidence())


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
    version = os.environ["PR80_VERSION"]
    legacy = version == "master"
    dual_color = red if legacy else green
    expected_view = {"original": 1, "custom75": CUSTOM_PERCENT / 100}.get(VIEW)
    if expected_view and abs(scale - expected_view) > 0.01:
        raise AssertionError(f"{VIEW} video scale {scale}, expected {expected_view}")
    # A physical bitmap follows the video in Original and with Zoom cursor enabled.
    follow = VIEW == "original" or ZOOM
    factor = scale if ZOOM and VIEW != "original" else 1
    size = REPLAY_DENSITY if legacy or follow else 1
    dual_size = 1 if legacy else size
    dual_tip = tuple(coord * dual_size for coord in outer.hotspot)
    large_tip = tuple(coord * size for coord in HOTSPOTS["custom64"])
    small_tip = tuple(coord * size for coord in outer.hotspot)
    Path("evidence").mkdir()
    stages = [
        ("dual", lambda: peer.show_variants(outer=outer, physical=physical), 32 * dual_size, dual_tip, dual_color),
        ("large", lambda: peer.show("custom64"), 64 * size, large_tip, green),
        ("small", lambda: peer.show("custom32"), 32 * size, small_tip, red),
        ("replay", lambda: peer.show_id(DUAL_CURSOR_ID), 32 * dual_size, dual_tip, dual_color),
        ("unknown", lambda: peer.connection().send(cursor_data=cursor_data(80004, outer, 0)), 32, outer.hotspot, red),
    ]
    # Enter the remote canvas before the first measured move.
    desktop.command("move", *points[-1])
    results = {}
    for index, (name, send, side, hotspot, color) in enumerate(stages):
        marker = index % len(points)
        start = len(peer.mouse_events)
        send()
        desktop.command("move", *points[marker])
        observed = desktop.cursor(side * factor, tuple(v * factor for v in hotspot), color)
        capture(desktop, points[marker], name)
        observed["input"] = check_click(peer.mouse_events, start, MARKERS[marker][0], tolerance=tolerance,
                                        click=lambda: desktop.command("click"), wait_for=wait_for)
        results[name] = observed
        print(name, observed, flush=True)
    arrow = capture_arrow(desktop, peer, points[0], scale=scale, factor=size * factor / REPLAY_DENSITY)
    return {"source": SOURCES[version], "arrow": arrow, "video_scale": scale, "view": VIEW, "zoom": ZOOM,
            "platform": sys.platform, "dpr": desktop.dpr, "stages": results}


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
        except AssertionError:
            print("Recent remote mouse events", peer.mouse_events[-6:])
            raise
        finally:
            if viewer.poll() is None:
                viewer.terminate()
                viewer.wait(timeout=TIMEOUT)
            else:
                print("Viewer launcher exited with status", viewer.returncode)


if __name__ == "__main__":
    run(*(Path(arg).resolve() for arg in sys.argv[1:]))
