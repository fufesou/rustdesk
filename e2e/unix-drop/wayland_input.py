"""Measure actual input at a native Wayland window that does not accept drops."""
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time

ROOT = Path.home()
EVENTS = ROOT / "input-events"
WIRE = ROOT / "input-window"
METHODS = ROOT / "methods"
CASE = "server::connection::wayland_permissions::refused_input_timing"
REFUSALS = 3
MICROS_PER_MS = 1_000


def receive():
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    def record(kind):
        now = time.time_ns() // MICROS_PER_MS
        with EVENTS.open("a") as log:
            print(kind, now, file=log)
        return False

    def key(window, event):
        if event.keyval in (Gdk.KEY_F7, Gdk.KEY_F8):
            return record(Gdk.keyval_name(event.keyval))
        return False

    assert os.environ["GDK_BACKEND"] == "wayland"
    target = Gtk.Window()
    target.set_decorated(False)
    target.set_default_size(900, 650)
    target.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON_PRESS_MASK |
                      Gdk.EventMask.BUTTON_RELEASE_MASK)
    target.connect("focus-in-event", lambda *_: record("focused"))
    target.connect("motion-notify-event", lambda *_: record("move"))
    target.connect("button-press-event", lambda *_: record("press"))
    target.connect("button-release-event", lambda *_: record("release"))
    target.connect("key-press-event", key)
    target.maximize()
    target.show_all()
    target.present()
    Gtk.main()


def send(client, command):
    client.stdin.write(command + "\n")
    client.stdin.flush()


def times(client, label):
    for line in client.stdout:
        if label in line:
            return tuple(map(int, line.partition(label)[2].split()))
    raise RuntimeError("Client stopped before " + label)


def observed(sent):
    events = {}
    for line in EVENTS.read_text().splitlines():
        kind, timestamp = line.split()
        micros = int(timestamp) - sent
        if micros < 0:
            continue
        # Mutter can send the drag's release to the target before the viewer's click.
        if kind == "release" and "press" not in events:
            kind = "prior-release"
        events.setdefault(kind, round(micros / MICROS_PER_MS, 1))
    return events


def portal(sent):
    markers = []
    for line in METHODS.read_text().splitlines():
        match = re.search(r"^mc\s+(\d+\.\d+).*Notify(Keyboard\w+|Pointer\w+)$", line.strip())
        if not match or "org.freedesktop.portal.RemoteDesktop" not in line:
            continue
        delta = float(match[1]) * 1_000_000 - sent
        if delta >= 0:
            markers.append((match[2], round(delta / MICROS_PER_MS, 1)))
    return markers


def trial(client, wait, refused):
    offset = WIRE.stat().st_size
    send(client, "ready")
    if refused:
        def offer():
            trace = WIRE.read_bytes()[offset:]
            return b"text/uri-list" in trace and re.search(rb"wl_data_device[@#]\d+\.enter\(", trace)

        wait("URI offer at the non-accepting Wayland window", offer, 5)
        send(client, "entered")
    sent, done = times(client, "Sent input ")
    if refused:
        start, end = times(client, "Refused drop ")
        assert start < sent <= done < end
        print("Refused drop in ms", (end - start) / MICROS_PER_MS,
              "input sent after", (sent - start) / MICROS_PER_MS)
    try:
        wait("remote click and trailing key", lambda: {"press", "release", "F8"} <= observed(sent).keys(), 3)
    finally:
        print("Input timing in ms", "refusal" if refused else "idle", "send span",
              (done - sent) / MICROS_PER_MS, "portal", portal(sent), "GTK", observed(sent))
    events = observed(sent)
    assert events["press"] <= events["release"]
    if not refused:
        assert "F7" in events and "move" in events
    assert not list((ROOT / "destination").iterdir())


def focus(client, wait):
    from wayland_session import WAYLAND, launch

    window = launch(WIRE.name, sys.executable, "-u", __file__, env=dict(WAYLAND, WAYLAND_DEBUG="client"))

    def drawn():
        if window.poll() is not None:
            raise RuntimeError("Native receiver exited before drawing")
        return b"attach(wl_buffer" in WIRE.read_bytes()

    wait("native Wayland target", drawn, 5)
    send(client, "focus")
    wait("initial click on the target", lambda: EVENTS.exists() and "release" in EVENTS.read_text(), 5)
    print("Verified the native receiver got an initial remote click")


def measure(viewer, grant_control):
    with sp.Popen(["timeout", "58s", os.environ["DROP_TEST"], CASE, "--exact", "--nocapture"],
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:
        grant_control(viewer.wait_for)
        try:
            focus(client, viewer.wait_for)
            for refused in [False] + [True] * REFUSALS + [False]:
                trial(client, viewer.wait_for, refused)
        except Exception:
            trace = WIRE.read_text(errors="replace")
            markers = ("attach(wl_buffer", "wl_keyboard", ".button(", ".key(", "text/uri-list",
                       "wl_data_device", "ValueError", "ImportError", "AttributeError", "TypeError")
            print("Receiver trace", {marker: trace.count(marker) for marker in markers})
            if EVENTS.exists():
                print("Receiver events", [line.split()[0] for line in EVENTS.read_text().splitlines()][-12:])
            raise
        output, _ = client.communicate()
        assert client.returncode == 0 and "1 passed" in output
    assert "rustdesk-drop-" not in Path("/proc/self/mountinfo").read_text()
    print("Verified two idle controls and", REFUSALS, "real Wayland drop refusals")


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true" and ROOT.is_relative_to(os.environ["RUNNER_TEMP"])
    receive()
