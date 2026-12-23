"""Compare two Android controllers using the same X11 session and a visible marker."""

from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import os
import subprocess
import sys
import time

from PIL import Image, ImageChops

sys.path.insert(0, str(Path.cwd() / "driver/e2e/trackpad"))
import ime
from cases import DOWN, HOVER, MOVE, SCROLL, UP, broadcast, frame, matches, measure
from run import process, start_host

API = 34
RESIZED = 768
SETTLE = 1
MARGIN = 100
MIN_ZOOM = 1.15
PIXEL_TOLERANCE = 4
POINTER_DOWN, POINTER_UP = 5, 6
RADII = range(96, 193, 12)
APP = ime.APP
TEMP = ime.TEMP


def target():
    import tkinter as tk

    window = tk.Tk()
    window.overrideredirect(True)
    window.geometry("1280x800+0+0")
    window.configure(background="black")
    window.attributes("-topmost", True)
    tk.Frame(window, bg="#00ff00", width=144, height=144).place(relx=.5, rely=.5, anchor="center")
    window.mainloop()


def marker(width):
    raw = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=ime.WAIT_SECONDS)
    with Image.open(BytesIO(raw)) as image:
        if image.size != (width, ime.HEIGHT):
            return None
        middle = image.crop((0, MARGIN, width, ime.HEIGHT - MARGIN))
        r, g, b = middle.convert("RGB").split()
        green = ImageChops.subtract(g, ImageChops.lighter(r, b))
        rect = green.point(lambda value: 255 if value > 150 else 0).getbbox()
    if not rect:
        return None
    left, top, right, bottom = rect
    if abs((right - left) - (bottom - top)) > PIXEL_TOLERANCE:
        return None
    return (left + right) // 2, (top + bottom) // 2 + MARGIN, right - left


def read_marker(width):
    time.sleep(SETTLE)
    return ime.wait_for(f"No square on the {width}px Android display", lambda: marker(width))


def pinch(width):
    x, y, before = read_marker(width)

    def pair(action, radius):
        return f"pair,{action},{x + radius},{x - radius},{y}"

    sequence = [frame("touch", DOWN, (x - RADII[0], y)), pair(POINTER_DOWN, RADII[0])]
    sequence.extend(pair(MOVE, radius) for radius in RADII[1:])
    sequence.extend([pair(POINTER_UP, RADII[-1]), frame("touch", UP, (x - RADII[-1], y))])
    event = measure(sequence)
    if event["down"]:
        raise AssertionError(f"Pinch triggered a press: {event}")
    after = read_marker(width)[2]
    print(f"Pinch on {width}px display, marker width {before} -> {after}px")
    return before, after


def check_mouse():
    center = read_marker(ime.WIDTH)[:2]
    right = center[0] + MARGIN, center[1]
    events = [
        ("move", [frame("mouse", HOVER, center), frame("mouse", HOVER, right)]),
        ("click", [frame("mouse", HOVER, center), frame("mouse", DOWN, center), frame("mouse", UP, center)]),
        ("wheel", [frame("mouse", SCROLL, center)]),
    ]
    for label, frames in events:
        event = measure(frames)
        print(f"X11 {label}: {event}")
        if not matches(label, event):
            raise AssertionError(f"Missing or extra {label} events")
        if label == "move":
            shift = read_marker(ime.WIDTH)[0] - center[0]
            print(f"Marker X displacement during hover: {shift}px")
    return shift


def launch(resources, label):
    shell = ime.shell
    if shell("pm", "list", "packages", APP) and shell("pm", "clear", APP) != "Success":
        raise RuntimeError("Failed to clear the disposable APK's data")
    apk = TEMP / f"{label}.apk"
    ime.adb("install", "--no-incremental", "-t", "-r", "-g", str(apk), timeout=ime.APK_INSTALL_TIMEOUT_SECONDS)
    shell("wm", "size", f"{ime.WIDTH}x{ime.HEIGHT}")
    shell("am", "force-stop", "com.google.android.apps.nexuslauncher")
    ime.write_phone_options("RustDesk2.toml", ime.OFFLINE_OPTIONS)
    private = resources.enter_context((TEMP / f"{label}-activity.log").open("w"))
    app = process(resources, ["adb", "shell", "am", "instrument", "-w", APP + "/.Replay"], private)
    resources.callback(shell, "am", "force-stop", APP)
    ime.wait_for("No test activity", lambda: broadcast("ready"))
    if app.poll() is not None:
        raise RuntimeError("Android instrumentation exited early")
    ime.connect()
    ime.wait_for("No remote toolbar", ime.toolbar, ime.CONNECTION_WAIT_SECONDS)


def exercise(label):
    print(f"Android API {API}, {label}")
    with ExitStack() as resources:
        launch(resources, label)
        control = pinch(ime.WIDTH)
        if control[1] < control[0] * MIN_ZOOM:
            raise AssertionError("Touch-only positive control did not enlarge the square")
        shift = check_mouse()
        ime.shell("wm", "size", f"{RESIZED}x{ime.HEIGHT}")
        first = pinch(RESIZED)
        repeat = pinch(RESIZED)
        # A fresh layout after touch can restore the detector. Check that the
        # same starting width still has room to zoom without another mouse event.
        ime.shell("wm", "size", f"{ime.WIDTH}x{ime.HEIGHT}")
        restored = pinch(ime.WIDTH)
        if abs(restored[0] - repeat[1]) > PIXEL_TOLERANCE or restored[1] < restored[0] * MIN_ZOOM:
            raise AssertionError("Missing zoom control after returning to touch")
        return [*control, shift, *first, *repeat, *restored]


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or int(ime.shell("getprop", "ro.build.version.sdk")) != API:
        raise RuntimeError("Requires the disposable Android 14 runner")
    ime.shell("wm", "density", str(ime.DENSITY))
    ime.shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    ime.shell("input", "keyevent", "KEYCODE_WAKEUP")
    ime.shell("wm", "dismiss-keyguard")
    with ExitStack() as resources:
        server, observer = start_host(resources, "1.5.5")
        square = process(resources, [sys.executable, __file__, "target"], subprocess.DEVNULL)
        master = exercise("master")
        candidate = exercise("candidate")
        if any(proc.poll() is not None for proc in (server, observer, square)):
            raise RuntimeError("Session host or X11 observer stopped")
        if any(abs(a - b) > PIXEL_TOLERANCE for a, b in zip(master, candidate, strict=True)):
            raise AssertionError(f"Android measurements changed: {master} -> {candidate}")
        print("Android comparison matched. Widths show whether each pinch actually zoomed.")


if __name__ == "__main__":
    if sys.argv[1:] == ["target"]:
        target()
    else:
        main()
