"""Run only on a disposable GitHub X11 desktop."""

import base64
from collections import Counter
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import time

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk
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


def wait_for(label, check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise RuntimeError("Timed out waiting for " + label)


def configure(password):
    (CONFIG / "peers").mkdir(parents=True)
    options = """[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
approve-mode = 'password'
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
    with LOG.open("ab") as output:
        return sp.Popen([APP, *args], cwd=APP.parent, env=env, stdout=output, stderr=output)


def logs():
    return LOG.read_text(errors="replace") if LOG.exists() else ""


def position(window, left):
    command("wmctrl", "-ir", window, "-b", "remove,maximized_vert,maximized_horz")
    command("xdotool", "windowsize", window, str(WIDTH), str(HEIGHT))
    command("xdotool", "windowmove", window, str(left), "35")
    command("xdotool", "windowactivate", "--sync", window)


def layout():
    target, _, _ = show(DEST, "nautilus")
    viewer = command("xdotool", "search", "--sync", "--onlyvisible", "--name",
                     r"127\.0\.0\.1").splitlines()[-1]
    position(target, 10)
    position(viewer, 1030)
    geom = dict(kv.split("=") for kv in
                command("xdotool", "getwindowgeometry", "--shell", viewer).splitlines())
    print("Remote window", geom["WIDTH"], geom["HEIGHT"], flush=True)
    print("Nautilus window", target, flush=True)
    return (int(geom["X"]) + int(geom["WIDTH"]) // 4,
            int(geom["Y"]) + int(geom["HEIGHT"]) * 11 // 20)


def drag(paths, point):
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
    proc = sp.Popen(["xdotool", *moves, "sleep", "0.3", "mouseup", "1"])
    wait_for("pointer release", lambda: proc.poll() is not None)
    assert proc.returncode == 0
    wait_for("GTK file URI request", lambda: supplied)
    assert all(supplied)
    print("GTK served file URIs to Flutter", flush=True)
    return win


def run():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    assert HOME.is_relative_to(os.environ["RUNNER_TEMP"])
    password = secrets.token_hex(12)
    configure(password)
    DEST.mkdir()
    source = HOME / "files"
    (source / "bundle" / "empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    data = bytes(i % 251 for i in range(PAYLOAD_SIZE))
    (source / nested).write_bytes(data)
    (source / "blank file.txt").write_bytes(b"")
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
    win = drag([source / "bundle", source / "blank file.txt"], layout())
    wait_for("Nautilus copy", lambda: (DEST / nested).exists() and
             (DEST / nested).stat().st_size == PAYLOAD_SIZE, 45)
    assert (DEST / nested).read_bytes() == data
    assert (source / nested).read_bytes() == data
    assert (DEST / "bundle" / "empty").is_dir()
    assert (DEST / "blank file.txt").read_bytes() == b""
    win.destroy()
    print("Verified Flutter session, Unicode, empty directory and file,", len(data), "bytes")


if __name__ == "__main__":
    try:
        run()
    except Exception:
        data = logs()
        print("Application log lines", len(data.splitlines()))
        print("Drop events", Counter(re.findall(r"RDTRACE [a-z]+(?: (?:[0-9]+|true|false))*", data)))
        print("Error modules", Counter(re.findall(r"ERROR +([a-z_:]+)", data)))
        print("Written entries", len(list(DEST.rglob("*"))))
        for line in command("wmctrl", "-lxG").splitlines():
            items = line.split()
            print("Window", int(items[0], 16), *items[2:6])
        for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame",
                       "Connection refused", "Peer exits", "Timeout", "Failed to connect",
                       "GLArea", "Unhandled Exception", "ERROR", "panicked at",
                       "Permission denied", "File manager refused", "File drop cancelled",
                       "Failed to mount", "File drop IPC failed", "Failed to connect to connection manager",
                       "Drop files onto", "Invalid file", "Unexpected file", "File manager did not",
                       "File transfer failed", "File drop stopped", "stream reset", "ipc connection closed"):
            print(marker, data.count(marker))
        raise
