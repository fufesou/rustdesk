"""Read the X server cursor and desktop pixels independently of RustDesk."""

from contextlib import contextmanager
import ctypes as c
from dataclasses import dataclass
import hashlib
import struct

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageGrab


class FixesImage(c.Structure):
    _fields_ = [("x", c.c_short), ("y", c.c_short), ("width", c.c_ushort), ("height", c.c_ushort),
                ("xhot", c.c_ushort), ("yhot", c.c_ushort), ("serial", c.c_ulong),
                ("pixels", c.POINTER(c.c_ulong)), ("atom", c.c_ulong), ("name", c.c_char_p)]


class XcursorImage(c.Structure):
    _fields_ = [("version", c.c_uint), ("size", c.c_uint), ("width", c.c_uint),
                ("height", c.c_uint), ("xhot", c.c_uint), ("yhot", c.c_uint),
                ("delay", c.c_uint), ("pixels", c.POINTER(c.c_uint32))]


X11 = c.CDLL("libX11.so.6")
FIXES = c.CDLL("libXfixes.so.3")
CURSOR = c.CDLL("libXcursor.so.1")
PTR, XID, INT, UINT = c.c_void_p, c.c_ulong, c.c_int, c.c_uint


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


OPEN = bind(X11, "XOpenDisplay", PTR, c.c_char_p)
CLOSE = bind(X11, "XCloseDisplay", INT, PTR)
FREE = bind(X11, "XFree", INT, PTR)
FLUSH = bind(X11, "XFlush", INT, PTR)
ATOM = bind(X11, "XInternAtom", XID, PTR, c.c_char_p, INT)
OWNER = bind(X11, "XGetSelectionOwner", XID, PTR, XID)
PROPERTY = bind(X11, "XGetWindowProperty", INT, PTR, XID, XID, c.c_long, c.c_long, INT, XID,
                c.POINTER(XID), c.POINTER(INT), c.POINTER(XID), c.POINTER(XID), c.POINTER(PTR))
READ_CURSOR = bind(FIXES, "XFixesGetCursorImage", c.POINTER(FixesImage), PTR)
CREATE = bind(CURSOR, "XcursorImageCreate", c.POINTER(XcursorImage), INT, INT)
DESTROY = bind(CURSOR, "XcursorImageDestroy", None, c.POINTER(XcursorImage))
LOAD = bind(CURSOR, "XcursorImageLoadCursor", XID, PTR, c.POINTER(XcursorImage))
DEFINE = bind(X11, "XDefineCursor", INT, PTR, XID, XID)
FREE_CURSOR = bind(X11, "XFreeCursor", INT, PTR, XID)


@dataclass
class Cursor:
    image: Image.Image
    hotspot: tuple
    pointer: tuple

    def evidence(self):
        return {"size": self.image.size, "alpha_bounds": self.image.getbbox(), "hotspot": self.hotspot,
                "pointer": self.pointer, "pixels_sha256": hashlib.sha256(self.image.tobytes()).hexdigest()}


@contextmanager
def connection(display):
    handle = OPEN(display.encode())
    if not handle:
        raise OSError(f"Cannot open test display {display}")
    try:
        yield handle
    finally:
        CLOSE(handle)


def rgba(value):
    return ((value >> 16) & 255, (value >> 8) & 255, value & 255, (value >> 24) & 255)


def cursor_image(display):
    with connection(display) as handle:
        pointer = READ_CURSOR(handle)
        if not pointer:
            raise OSError("XFixesGetCursorImage returned no image")
        try:
            source = pointer.contents
            image = Image.new("RGBA", (source.width, source.height))
            image.putdata([rgba(source.pixels[i]) for i in range(source.width * source.height)])
            return Cursor(image, (source.xhot, source.yhot), (source.x, source.y))
        finally:
            FREE(pointer)


def set_cursor(handle, window, cursor):
    raster = CREATE(*cursor.image.size)
    if not raster:
        raise OSError("XcursorImageCreate returned no image")
    try:
        raster.contents.xhot, raster.contents.yhot = cursor.hotspot
        for i, (r, g, b, a) in enumerate(cursor.image.getdata()):
            raster.contents.pixels[i] = (a << 24) | (r << 16) | (g << 8) | b
        resource = LOAD(handle, raster)
        if resource == 0:
            raise OSError("XcursorImageLoadCursor returned no cursor")
        DEFINE(handle, window, resource)
        FREE_CURSOR(handle, resource)
        FLUSH(handle)
    finally:
        DESTROY(raster)


def root_setting(handle):
    selection = ATOM(handle, b"_XSETTINGS_S0", True)
    if not selection:
        return b""
    owner = OWNER(handle, selection)
    if not owner:
        return b""
    kind, size, count, extra, value = XID(), INT(), XID(), XID(), PTR()
    name = ATOM(handle, b"_XSETTINGS_SETTINGS", True)
    if not name:
        return b""
    status = PROPERTY(handle, owner, name, 0, 16384, False, name, kind, size, count, extra, value)
    try:
        if status == 0 and kind.value == 0:
            return b""
        if status != 0 or size.value != 8 or extra.value != 0:
            raise OSError("Cannot read the complete XSETTINGS property")
        return c.string_at(value, count.value)
    finally:
        if value:
            FREE(value)


def window_scaling(display):
    with connection(display) as handle:
        data = root_setting(handle)
    if not data:
        return None
    prefix = "<" if data[0] == 0 else ">"
    count = struct.unpack_from(prefix + "I", data, 8)[0]
    offset = 12
    for _ in range(count):
        kind, length = struct.unpack_from(prefix + "BxH", data, offset)
        name = data[offset + 4:offset + 4 + length]
        offset += 8 + ((length + 3) & ~3)
        if kind == 0:
            value = struct.unpack_from(prefix + "i", data, offset)[0]
            if name == b"Gdk/WindowScalingFactor":
                return value
            offset += 4
        elif kind == 1:
            length = struct.unpack_from(prefix + "I", data, offset)[0]
            offset += 4 + ((length + 3) & ~3)
        elif kind == 2:
            offset += 8
        else:
            raise ValueError(f"Unknown XSETTINGS property type: {kind}")
    return None


def frame(display, box=None):
    return ImageGrab.grab(bbox=box, xdisplay=display)


def color_bounds(image, rgb, tolerance):
    return color_mask(image, rgb, tolerance).getbbox()


def color_mask(image, rgb, tolerance):
    bands = [band.point(lambda value: 255 if abs(value - target) <= tolerance else 0)
             for band, target in zip(image.split(), rgb)]
    return ImageChops.multiply(ImageChops.multiply(bands[0], bands[1]), bands[2])


def color_regions(image, rgb, tolerance):
    # Remove anti-aliased text and single-pixel noise before locating solid video marks.
    remaining = color_mask(image, rgb, tolerance).filter(ImageFilter.MinFilter(3))
    while bounds := remaining.getbbox():
        left, top, right, _ = bounds
        row = remaining.crop((left, top, right, top + 1)).tobytes()
        x = left + row.index(255)
        ImageDraw.floodfill(remaining, (x, top), 128)
        box = remaining.point(lambda value: 255 if value == 128 else 0).getbbox()
        yield box
        remaining = remaining.point(lambda value: 255 if value == 255 else 0)
