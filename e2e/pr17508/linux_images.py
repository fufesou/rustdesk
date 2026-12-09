"""Exercise a real image offer and paste on X11 and Wayland."""
import subprocess

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib

from common import record, wait_for
from desktop import Gdk, Gtk

PNG = "image/png"
SIZE = 2
RGBA = 4
BITS = 8
PROBE_TIMEOUT = 10
MARKER = "RD-QA-image-ready"
RED = bytes((255, 0, 0, 255))
GREEN = bytes((0, 255, 0, 255))
BLUE = bytes((0, 0, 255, 255))
WHITE = bytes((255, 255, 255, 255))
PIXELS = RED + GREEN + BLUE + WHITE


def offer(peer, pixels):
    image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pixels), GdkPixbuf.Colorspace.RGB,
                                          True, BITS, SIZE, SIZE, SIZE * RGBA)
    success, data = image.save_to_bufferv("png", [], [])
    if not success:
        raise RuntimeError("Unable to encode the image clipboard fixture")
    if peer.name == "Wayland":
        peer.offer("wl-copy", "--type", PNG, data=data)
    else:
        peer.offer("xclip", "-selection", "clipboard", "-target", PNG, "-in", data=data)


def wayland_image(peer):
    command = [*peer.prefix, "wl-paste"]
    types = subprocess.run([*command, "--list-types"], capture_output=True, text=True, timeout=PROBE_TIMEOUT)
    if types.returncode and types.stderr.strip() != "Nothing is copied":
        raise RuntimeError(f"Unable to query Wayland clipboard types: {types.stderr.strip()}")
    if PNG not in types.stdout.splitlines():
        return None
    image = subprocess.check_output([*command, "--type", PNG], timeout=PROBE_TIMEOUT)
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(image)
    loader.close()
    return loader.get_pixbuf()


def paste(peer):
    if peer.name == "Wayland":
        image = wayland_image(peer)
    else:
        image = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_image()
    if image is None:
        return None
    if not image.get_has_alpha():
        image = image.add_alpha(False, 0, 0, 0)
    width, height = image.get_width(), image.get_height()
    pixels, stride = image.get_pixels(), image.get_rowstride()
    return width, height, b"".join(pixels[row:row + width * RGBA] for row in range(0, height * stride, stride))


def expect(peer, pixels):
    value = (SIZE, SIZE, pixels) if pixels is not None else None
    wait_for(f"{peer.name} did not paste the expected image", lambda: paste(peer) == value)


def roundtrip(controller, host):
    controller.put(MARKER)
    host.expect(MARKER)
    for source, target, pixels in ((host, controller, PIXELS), (controller, host, WHITE + RED + GREEN + BLUE)):
        offer(source, pixels)
        expect(source, pixels)
        expect(target, pixels)
        record(f"A native image copied on {source.name} pasted on {target.name} with all pixels intact")
    controller.close()
    expect(host, None)
    host.expect("")
    record("Opted-in disconnect removed the image from the Wayland host clipboard")
