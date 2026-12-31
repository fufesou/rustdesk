"""Run only on a disposable GitHub X11 desktop."""

import base64
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys
import time
from typing import NamedTuple

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk
from x11 import command, show

APP = Path("flutter/build/linux/x64/debug/bundle/rustdesk").resolve()
HOME = Path.home()
CONFIG = HOME / ".config/rustdesk"
LOG = HOME / "session.log"
DEST = HOME / "rd-x11-live-drop"
PORT = "127.0.0.1:21118"
WIDTH = 1000
HEIGHT = 930
PAYLOAD_SIZE = 2_097_201
# _msgboxColor in common.dart. Inspect only the central strip of the viewer.
ERROR_ICON_RGB = bytes.fromhex("e04f5f")
MIN_ICON_PIXELS = 100


class Viewer(NamedTuple):
    window: str
    point: tuple
    screen: Gdk.Screen


def wait_for(label, check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        try:
            value = check()
        except GLib.Error as error:
            # Nautilus can remove a widget while AT-SPI walks the live tree.
            if error.domain != "atspi_error" or not error.message.startswith(
                    ("Object does not exist at path", "No such interface “org.a11y.atspi.Accessible” on object at path")):
                raise
            print("AT-SPI object disappeared while waiting for", label)
            value = None
        if value:
            return value
        time.sleep(0.05)
    raise RuntimeError("Timed out waiting for " + label)


def configure(password=None):
    (CONFIG / "peers").mkdir(parents=True)
    options = f"""[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
approve-mode = '{"password" if password else "click"}'
verification-method = 'use-permanent-password'
enable-file-transfer = 'Y'
enable-keyboard = 'Y'
"""
    profile = """enable-file-copy-paste = true
view_style = 'adaptive'
disable_audio = true
[info]
platform = 'Linux'
"""
    if password:
        (CONFIG / "RustDesk.toml").write_text(f"password = '{password}'\n")
    (CONFIG / "RustDesk2.toml").write_text(options)
    (CONFIG / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n"
        "enable-open-new-connections-in-tabs = 'N'\n")
    (CONFIG / "RustDesk_default.toml").write_text(
        "[options]\nenable-file-copy-paste = 'Y'\nview_style = 'adaptive'\n")
    for name in ["127.0.0.1", "base64_" + base64.b64encode(PORT.encode()).decode()]:
        (CONFIG / "peers" / (name + ".toml")).write_text(profile)


def start(*args):
    # Debug builds use env_logger on stderr. Keep application output inside the disposable desktop.
    env = dict(os.environ, RUST_LOG="info,librustdesk::ui_session_interface=debug")
    cmd = [APP, *args]
    if args and args[0] == "--connect":
        env["DISPLAY"] = os.environ["VIEWER_DISPLAY"]
        cmd = ["dbus-run-session", "--", *cmd]
    with LOG.open("ab") as output:
        return sp.Popen(cmd, cwd=APP.parent, env=env, stdout=output, stderr=output)


def logs():
    return LOG.read_text(errors="replace") if LOG.exists() else ""


def controller(*args):
    return command("env", "DISPLAY=" + os.environ["VIEWER_DISPLAY"], *args)


def position(window, left, run=command):
    run("wmctrl", "-ir", window, "-b", "remove,maximized_vert,maximized_horz")
    run("xdotool", "windowsize", window, str(WIDTH), str(HEIGHT))
    run("xdotool", "windowmove", window, str(left), "35")
    run("xdotool", "windowactivate", "--sync", window)


def layout():
    # The two drags must not compete for the same XdndSelection or pointer.
    display = Gdk.Display.open(os.environ["VIEWER_DISPLAY"])
    assert display is not None and display != Gdk.Display.get_default()
    target, _, _ = show(DEST, "nautilus")
    viewer = controller("xdotool", "search", "--sync", "--onlyvisible", "--name",
                        r"127\.0\.0\.1").splitlines()[-1]
    position(target, 10)
    position(viewer, 1030, controller)
    geom = dict(kv.split("=") for kv in
                controller("xdotool", "getwindowgeometry", "--shell", viewer).splitlines())
    print("Remote window", geom["WIDTH"], geom["HEIGHT"], flush=True)
    point = (int(geom["X"]) + int(geom["WIDTH"]) // 4,
             int(geom["Y"]) + int(geom["HEIGHT"]) * 11 // 20)
    return Viewer(viewer, point, display.get_default_screen())


def drag(paths, point, after_release=()):
    supplied = []
    def provide(widget, ctx, selection, info, timestamp):
        supplied.append(selection.set_uris([p.as_uri() for p in paths]))

    win = Gtk.Window()
    win.set_decorated(False)
    win.set_keep_above(True)
    win.set_default_size(120, 85)
    button = Gtk.Button(label="File source")
    win.add(button)
    button.drag_source_set(Gdk.ModifierType.BUTTON1_MASK,
                           [Gtk.TargetEntry.new("text/uri-list", 0, 0)],
                           Gdk.DragAction.COPY)
    button.connect("drag-data-get", provide)
    ended = []
    button.connect("drag-end", lambda *_: ended.append(True))
    win.move(16, 10)
    win.show_all()
    drawn = []
    win.get_frame_clock().connect_after("after-paint", lambda *args: drawn.append(True))
    wait_for("first GTK paint", lambda: drawn)
    win.get_display().sync()
    x, y = win.get_position()
    a, b = point
    moves = ["mousemove", str(x + 30), str(y + 30), "mousedown", "1"]
    for u, v in [(x + 55, y + 44), (a - 25, b - 24), (a, b)]:
        moves += ["sleep", "0.25", "mousemove", str(u), str(v)]
    moves += ["sleep", "0.3", "mouseup", "1"]
    for u, v in after_release:
        moves += ["sleep", "0.008", "mousemove", str(u), str(v)]
    proc = sp.Popen(["xdotool", *moves])
    wait_for("pointer release", lambda: proc.poll() is not None)
    assert proc.returncode == 0
    wait_for("GTK file URI request", lambda: supplied)
    assert all(supplied)
    wait_for("GTK drag completion", lambda: ended)
    print("GTK served file URIs to Flutter", flush=True)
    return win


def controller_drag(paths, viewer):
    env = dict(os.environ, DISPLAY=os.environ["VIEWER_DISPLAY"])
    args = [sys.executable, __file__, "--drag", *map(str, viewer.point), *paths]
    with sp.Popen(args, env=env) as sender:
        wait_for("controller gesture", lambda: sender.poll() is not None, 45)
        assert sender.returncode == 0


def rejection_visible(viewer):
    x, y = viewer.point
    image = Gdk.pixbuf_get_from_window(viewer.screen.get_root_window(), x - WIDTH // 8,
                                       y - HEIGHT // 4, WIDTH // 2, HEIGHT // 3)
    return image.get_pixels().count(ERROR_ICON_RGB) >= MIN_ICON_PIXELS


def mounts():
    return [Path(line.split()[4]) for line in Path("/proc/self/mountinfo").read_text().splitlines()
            if "/rustdesk-drop-" in line]


def reject_drop(paths, viewer):
    refused = []

    def refuse(widget, context, x, y, timestamp):
        Gdk.drag_status(context, Gdk.DragAction(0), timestamp)
        refused.append(any(t.name() == "text/uri-list" for t in context.list_targets()))
        return True

    # Receive the controlled side's XdndPosition and explicitly refuse the file offer.
    cover = Gtk.Window()
    cover.drag_dest_set(Gtk.DestDefaults(0), [Gtk.TargetEntry.new("text/uri-list", 0, 0)],
                        Gdk.DragAction.COPY)
    cover.connect("drag-motion", refuse)
    cover.set_accept_focus(False)
    cover.set_keep_above(True)
    cover.set_default_size(WIDTH // 2, HEIGHT * 3 // 4)
    cover.move(WIDTH // 4, HEIGHT // 4)
    cover.show_all()
    assert not rejection_visible(viewer)
    controller_drag(paths, viewer)
    wait_for("native file offer at the rejecting window", lambda: any(refused))
    print("Rejected an Xdnd file offer on the controlled desktop", flush=True)
    wait_for("file drop rejection dialog", lambda: rejection_visible(viewer))
    assert not any(DEST.iterdir())
    assert not mounts()
    cover.destroy()
    controller("xdotool", "windowactivate", "--sync", viewer.window, "key", "Return")
    wait_for("dismissed rejection dialog", lambda: not rejection_visible(viewer))
    print("Verified a refused drop and mount cleanup before retrying", flush=True)


def login():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    assert HOME.is_relative_to(os.environ["RUNNER_TEMP"])
    password = secrets.token_hex(12)
    configure(password)
    DEST.mkdir()
    server = start("--server")
    wait_for("direct service", lambda: ":21118" in command("ss", "-ltn"))
    assert server.poll() is None
    start("--connect", PORT, "--password", password)
    wait_for("login", lambda: "handle_peer_info :" in logs(), 50)
    assert "has_file_drop" in logs()
    wait_for("remote video", lambda: "Received first video frame" in logs())
    wait_for("connection manager", lambda: sp.run(
        ["pgrep", "-f", r"/rustdesk --cm$"], stdout=sp.DEVNULL).returncode == 0)
    print("Login, connection manager, drop capability and first video frame verified", flush=True)
    return layout()


def report_retry(viewer, received):
    import re
    print("Retry delivered", received.is_file(), "mounted", bool(mounts()), "error", rejection_visible(viewer))
    win = command("xdotool", "search", "--onlyvisible", "--name", DEST.name).splitlines()[-1]
    print("Nautilus focused", command("xdotool", "getactivewindow") == win)
    for line in logs().splitlines():
        if re.fullmatch(r"RD_PROBE aware \d+", line):
            print("Retry target is Nautilus", line.split()[-1] == win)
        elif re.fullmatch(r"RD_PROBE (start \d+ \d+|busy|read|cancelled|pointer (true|false)|dropped|finished|refused)", line):
            print(line)
        elif line.startswith("RD_PROBE error "):
            print("Error type", next((s for s in ("File drop cancelled", "File manager", "Permission denied",
                  "Drop files onto", "Another drop", "Unexpected", "Failed to mount", "Invalid", "Too many")
                  if s in line), "Unrecognized"))


def run():
    viewer = login()
    source = HOME / "files"
    (source / "bundle" / "empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    data = bytes(i % 251 for i in range(PAYLOAD_SIZE))
    (source / nested).write_bytes(data)
    (source / "blank file.txt").write_bytes(b"")
    paths = [source / "bundle", source / "blank file.txt"]
    reject_drop(paths, viewer)
    controller_drag(paths, viewer)
    wait_for("Nautilus copy", lambda: (DEST / nested).exists() and
             (DEST / nested).stat().st_size == PAYLOAD_SIZE and
             (DEST / "bundle" / "empty").is_dir() and
             (DEST / "blank file.txt").is_file() and not mounts(), 45)
    assert (DEST / nested).read_bytes() == data
    assert (source / nested).read_bytes() == data
    assert not any((DEST / "bundle" / "empty").iterdir())
    assert (DEST / "blank file.txt").read_bytes() == b""
    assert logs().count("handle_peer_info :") == 1, "Viewer reconnected after rejection"
    print("Verified successful retry in the same Flutter session", flush=True)
    print("Verified Flutter session, Unicode, empty directory and file,", len(data), "bytes")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--drag"]:
        assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["DISPLAY"] == ":98"
        drag(list(map(Path, sys.argv[4:])), tuple(map(int, sys.argv[2:4]))).destroy()
        sys.exit(0)
    try:
        run()
    except Exception:
        data = logs()
        print("Application log lines", len(data.splitlines()))
        for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame",
                       "Connection refused", "Peer exits", "Timeout", "Failed to connect",
                       "GLArea", "Unhandled Exception", "ERROR", "panicked at",
                       "Permission denied", "File manager refused", "File drop cancelled",
                       "Failed to mount", "File drop IPC failed"):
            print(marker, data.count(marker))
        raise
