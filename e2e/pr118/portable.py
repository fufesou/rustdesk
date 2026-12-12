"""Run a portable RustDesk host and report native scroll positions."""

import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import gi

gi.require_versions({"Gtk": "3.0", "Gdk": "3.0"})
from gi.repository import Gdk, GLib, Gtk

DIRECT_PORT = 21118
STARTUP_SECONDS = 25
SOCKET_TIMEOUT = 0.2
WAIT_SECONDS = 0.1
SCROLL_SIZE = (9000, 9000)
SCREEN_CENTER = (640, 400)
WINDOW_NAME = "PR 118 scroll target"
LABEL_SPACING = 450


def configure_host(password):
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "rustdesk"
    config.mkdir(mode=0o700, parents=True, exist_ok=True)
    (config / "RustDesk.toml").write_text(f"password = '{password}'\n")
    (config / "RustDesk2.toml").write_text(
        "[options]\ndirect-server = 'Y'\ncustom-rendezvous-server = '127.0.0.1'\n"
        "enable-lan-discovery = 'N'\napprove-mode = 'password'\n"
        "verification-method = 'use-permanent-password'\n"
    )


def wait_for_host(process):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        status = process.poll()
        if status is not None:
            raise RuntimeError(f"Packaged host exited with status {status}")
        with socket.socket() as conn:
            conn.settimeout(SOCKET_TIMEOUT)
            if conn.connect_ex(("127.0.0.1", DIRECT_PORT)) == 0:
                return
        time.sleep(WAIT_SECONDS)
    raise TimeoutError("Packaged host did not listen on the direct port")


def track_clicks(window, position):
    clicks = position.with_suffix(".clicks")
    clicks.write_text("")

    def record_click(*_event):
        with clicks.open("a") as log:
            log.write("primary\n")

    gesture = Gtk.GestureMultiPress.new(window)
    gesture.set_button(Gdk.BUTTON_PRIMARY)
    gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    gesture.connect("released", record_click)
    window.click_gesture = gesture


def scroll_target(position):
    window = Gtk.Window(title=WINDOW_NAME)
    window.set_default_size(1280, 800)
    wayland = os.environ["XDG_SESSION_TYPE"] == "wayland"
    if wayland:
        window.fullscreen()
    else:
        track_clicks(window, position)
    scroll = Gtk.ScrolledWindow()
    content = Gtk.Layout()
    content.set_size(*SCROLL_SIZE)
    for x in range(0, SCROLL_SIZE[0], LABEL_SPACING):
        for y in range(0, SCROLL_SIZE[1], LABEL_SPACING):
            content.put(Gtk.Label(label=f"Column {x}, row {y}"), x, y)
    scroll.add(content)
    window.add(scroll)
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    adjustments = (scroll.get_hadjustment(), scroll.get_vadjustment())

    def update(_adjustment):
        temporary = position.with_suffix(".tmp")
        temporary.write_text(",".join(str(axis.get_value()) for axis in adjustments))
        temporary.replace(position)

    def initialize():
        if any(axis.get_upper() <= axis.get_page_size() for axis in adjustments):
            return GLib.SOURCE_CONTINUE
        for axis in adjustments:
            axis.set_value((axis.get_upper() - axis.get_page_size()) / 2)
            axis.connect("value-changed", update)
        if not wayland:
            display = window.get_display()
            pointer = display.get_default_seat().get_pointer()
            pointer.warp(window.get_screen(), *SCREEN_CENTER)
            display.sync()
        update(None)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, initialize)
    return window


def run(bundle, password_file, position_file):
    configure_host(Path(password_file).read_text().strip())
    window = scroll_target(Path(position_file))
    binary = Path(bundle) / "usr/share/rustdesk/rustdesk"
    command = [binary]
    if os.environ["XDG_SESSION_TYPE"] == "x11":
        command.append("--server")
    process = subprocess.Popen(command)
    try:
        wait_for_host(process)
        window.present()
        run_window(window)
    finally:
        process.terminate()
        process.wait(timeout=5)


def run_window(window):
    def quit_window():
        Gtk.main_quit()
        return GLib.SOURCE_REMOVE

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, quit_window)
    Gtk.main()
    window.destroy()


if __name__ == "__main__":
    if sys.argv[1] == "--target-only":
        run_window(scroll_target(Path(sys.argv[2])))
    else:
        run(*sys.argv[1:])
