"""Draw a known source cursor and record real input at the receiver."""

import ctypes as c
import json
import os
from pathlib import Path
import sys
import time

from PIL import Image, ImageDraw

from x11 import Cursor, INT, PTR, UINT, X11, XID, bind, connection, FLUSH, set_cursor


HOST_SIZE = (960, 640)
MARKERS = (((276, 242), (240, 241, 24)), ((681, 419), (22, 213, 223)))
MARKER_HALF_SIZE = 18
BACKGROUND = (32, 52, 66)
FRAME_UPDATE_COLOR = (74, 94, 108)
FRAME_UPDATE_SIDE = 24
FRAME_UPDATE_SECONDS = 1.0
CURSOR_COLORS = {"custom32": ((246, 22, 69), (112, 242, 53)),
                 "custom64": ((35, 233, 170), (232, 39, 244))}
HOTSPOTS = {"custom32": (7, 19), "custom64": (36, 12)}
CURSOR_SIZES = {"custom32": 32, "custom64": 64}
THIN_ALPHA_CURSOR = "thin-alpha"
THIN_ALPHA_WIDTH = 64
THIN_ALPHA_COLORS = ((24, 60, 16, 128), (96, 24, 48, 192))
POLL_SECONDS = 0.025
SURFACE_FILE = "surface"
MOTION, BUTTON_PRESS, BUTTON_RELEASE, EXPOSE = 6, 4, 5, 12
BUTTON1 = 1 << 8
INPUT_EVENTS = (1 << 2) | (1 << 3) | (1 << 6) | (1 << 15)
OVERRIDE_REDIRECT = 1 << 9


class Attributes(c.Structure):
    _fields_ = [(name, XID) for name in ("back_pixmap", "back_pixel", "border_pixmap", "border_pixel")] + [
        ("bit_gravity", INT), ("win_gravity", INT), ("backing_store", INT), ("backing_planes", XID),
        ("backing_pixel", XID), ("save_under", INT), ("event_mask", c.c_long),
        ("do_not_propagate_mask", c.c_long), ("override_redirect", INT), ("colormap", XID), ("cursor", XID)]


class Input(c.Structure):
    _fields_ = [("type", INT), ("serial", XID), ("send_event", INT), ("display", PTR),
                ("window", XID), ("root", XID), ("subwindow", XID), ("time", XID),
                ("x", INT), ("y", INT), ("x_root", INT), ("y_root", INT), ("state", UINT),
                ("button", UINT), ("same_screen", INT)]


class Event(c.Union):
    _fields_ = [("input", Input), ("pad", c.c_long * 24)]


ROOT = bind(X11, "XDefaultRootWindow", XID, PTR)
SCREEN = bind(X11, "XDefaultScreen", INT, PTR)
WIDTH = bind(X11, "XDisplayWidth", INT, PTR, INT)
HEIGHT = bind(X11, "XDisplayHeight", INT, PTR, INT)
WINDOW = bind(X11, "XCreateSimpleWindow", XID, PTR, XID, INT, INT, UINT, UINT, UINT, XID, XID)
CHANGE = bind(X11, "XChangeWindowAttributes", INT, PTR, XID, XID, c.POINTER(Attributes))
SELECT = bind(X11, "XSelectInput", INT, PTR, XID, c.c_long)
MAP = bind(X11, "XMapWindow", INT, PTR, XID)
GC = bind(X11, "XCreateGC", PTR, PTR, XID, XID, PTR)
COLOR = bind(X11, "XSetForeground", INT, PTR, PTR, XID)
RECTANGLE = bind(X11, "XFillRectangle", INT, PTR, XID, PTR, INT, INT, UINT, UINT)
PENDING = bind(X11, "XPending", INT, PTR)
NEXT = bind(X11, "XNextEvent", INT, PTR, c.POINTER(Event))


def make_cursor(name, density):
    if name == THIN_ALPHA_CURSOR:
        width = THIN_ALPHA_WIDTH * density
        image = Image.new("RGBA", (width, density), THIN_ALPHA_COLORS[0])
        image.paste(THIN_ALPHA_COLORS[1], (width // 2, 0, width, density))
        return Cursor(image, (width - 1, 0), (0, 0))
    side = CURSOR_SIZES[name] * density
    colors = CURSOR_COLORS[name]
    image = Image.new("RGBA", (side, side))
    painter = ImageDraw.Draw(image)
    painter.rectangle((side // 8, side // 8, side * 7 // 8 - 1, side * 5 // 8 - 1), fill=(*colors[0], 255))
    painter.rectangle((side // 8, side * 5 // 8, side * 3 // 8 - 1, side * 7 // 8 - 1), fill=(*colors[1], 255))
    return Cursor(image, tuple(value * density for value in HOTSPOTS[name]), (0, 0))


def make_frame():
    image = Image.new("RGB", HOST_SIZE, BACKGROUND)
    painter = ImageDraw.Draw(image)
    for (x, y), color in MARKERS:
        painter.rectangle((x - MARKER_HALF_SIZE, y - MARKER_HALF_SIZE,
                           x + MARKER_HALF_SIZE - 1, y + MARKER_HALF_SIZE - 1), fill=color)
    return image


def rgb24(color):
    return int.from_bytes(bytes(color), "big")


class Surface:
    def __init__(self, handle):
        self.handle = handle
        screen = SCREEN(handle)
        size = (WIDTH(handle, screen), HEIGHT(handle, screen))
        self.window = WINDOW(handle, ROOT(handle), 0, 0, *size, 0, 0, rgb24(BACKGROUND))
        CHANGE(handle, self.window, OVERRIDE_REDIRECT, c.byref(Attributes(override_redirect=True)))
        SELECT(handle, self.window, INPUT_EVENTS)
        self.gc = GC(handle, self.window, 0, None)
        MAP(handle, self.window)

    def paint(self):
        for (x, y), color in MARKERS:
            COLOR(self.handle, self.gc, rgb24(color))
            RECTANGLE(self.handle, self.window, self.gc, x - MARKER_HALF_SIZE, y - MARKER_HALF_SIZE,
                      2 * MARKER_HALF_SIZE, 2 * MARKER_HALF_SIZE)
        FLUSH(self.handle)

    def serve(self, directory, density):
        cursor = None
        shape_path = directory / "shape"
        event = Event()
        self.paint()
        (directory / SURFACE_FILE).write_text(str(self.window))
        next_frame = time.monotonic() + FRAME_UPDATE_SECONDS
        changed = False
        with (directory / "input.jsonl").open("w", buffering=1) as events:
            while True:
                shape = shape_path.read_text().strip()
                if shape != cursor:
                    set_cursor(self.handle, self.window, make_cursor(shape, density))
                    cursor = shape
                while PENDING(self.handle):
                    NEXT(self.handle, c.byref(event))
                    self.handle_event(event.input, events)
                now = time.monotonic()
                if now >= next_frame:
                    changed = not changed
                    self.update_frame(changed)
                    next_frame = now + FRAME_UPDATE_SECONDS
                time.sleep(POLL_SECONDS)

    def update_frame(self, changed):
        # X11 capture suppresses identical frames. Keep the fixture producing new frames for new viewers.
        COLOR(self.handle, self.gc, rgb24(FRAME_UPDATE_COLOR if changed else BACKGROUND))
        origin = tuple(bound - FRAME_UPDATE_SIDE for bound in HOST_SIZE)
        RECTANGLE(self.handle, self.window, self.gc, *origin, FRAME_UPDATE_SIDE, FRAME_UPDATE_SIDE)
        FLUSH(self.handle)

    def handle_event(self, event, events):
        if event.type == EXPOSE:
            self.paint()
        elif event.type == MOTION and event.state & BUTTON1:
            self.record(event, events, "drag")
        elif event.type in (BUTTON_PRESS, BUTTON_RELEASE) and event.button == 1:
            self.record(event, events, "press" if event.type == BUTTON_PRESS else "release")

    @staticmethod
    def record(event, events, kind):
        events.write(json.dumps({"event": kind, "x": event.x_root, "y": event.y_root}) + "\n")


if __name__ == "__main__":
    with connection(os.environ["DISPLAY"]) as display:
        Surface(display).serve(Path(sys.argv[1]), int(sys.argv[2]))
