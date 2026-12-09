"""Use the packaged RustDesk program and the live X11 CLIPBOARD selection."""
import os
import re
import socket
import subprocess
from pathlib import Path

import gi
gi.require_versions({"Gtk": "3.0", "Gdk": "3.0"})
from gi.repository import Gdk, Gtk
from Xlib import X, display

from common import DESKTOP_CONTROLLER_TARGET, FORWARD, PASSWORD, PORT, TEMP, cmd, host_configs, peer_name, wait_for

CONFIG = Path(os.environ["XDG_CONFIG_HOME"]) / "rustdesk"
BINARY = Path(os.environ.get("CLIPBOARD_PEER_BUNDLE", TEMP)) / "desktop/usr/share/rustdesk/rustdesk"
SERVER_LOG = Path.home() / ".local/share/logs/RustDesk/server"
OWNERS = []
CLIENTS = []
STARTUP_FAILURE = re.compile(r"error|fatal|critical|failed|panicked|assertion|not found|abort|GLX|EGL", re.I)


def paste():
    return Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text() or ""


def put(text):
    owner = subprocess.Popen(["xclip", "-quiet", "-selection", "clipboard", "-in"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    owner.stdin.write(text.encode())
    owner.stdin.close()
    OWNERS.append(owner)
    wait_for("X11 did not accept local test text", lambda: paste() == text)


def clear():
    conn = display.Display()
    try:
        selection = conn.intern_atom("CLIPBOARD")
        conn.create_resource_object("window", X.NONE).set_selection_owner(selection, X.CurrentTime)
        conn.sync()
        if conn.get_selection_owner(selection) != X.NONE:
            raise AssertionError("X11 retained its selection owner after a native clear")
    finally:
        conn.close()


def listening():
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", PORT)) == 0


def host():
    CONFIG.mkdir(parents=True)
    for name, content in host_configs().items():
        (CONFIG / name).write_text(content)
    with (TEMP / "desktop-process.log").open("w") as log:
        server = subprocess.Popen([BINARY, "--server"], stdout=log, stderr=log)
    def ready():
        if server.poll() is not None:
            raise RuntimeError(f"Packaged X11 host exited with code {server.returncode}")
        return listening()

    wait_for("Packaged X11 host did not listen on the configured direct port", ready, seconds=45)
    return server


def established(port):
    output = cmd(["ss", "-Htn", "state", "established", f"( sport = :{port} or dport = :{port} )"])
    return bool(output)


def authenticated_count():
    return sum(
        log.read_text(errors="replace").count("peer info supported_encoding:")
        for log in SERVER_LOG.glob("*.log")
    )


def controller_started(process, output):
    status = process.poll()
    if status not in (None, 0):
        messages = []
        for line in output.read_text(errors="replace").splitlines():
            if STARTUP_FAILURE.search(line):
                line = line.replace(PASSWORD, "<redacted>")
                messages.append(re.sub(r"\b\d{6,}\b", "<number>", line)[:350])
        failure = "\n".join(messages[-16:]) or "No startup error was written to stderr"
        raise RuntimeError(f"X11 controller startup exited with {status}\n{failure}")
    return established(FORWARD)


def controller(profile):
    target = CONFIG / "peers" / peer_name(DESKTOP_CONTROLLER_TARGET)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(profile)
    output = TEMP / "desktop-controller.log"
    with output.open("w") as log:
        process = subprocess.Popen([BINARY, "--connect", DESKTOP_CONTROLLER_TARGET, "--password", PASSWORD],
                                   stdout=log, stderr=log)
    CLIENTS.append(process)
    try:
        wait_for("Linux controller failed to connect to adb's local forward", lambda: controller_started(process, output))
    except AssertionError as error:
        with socket.socket() as sock:
            forward_open = sock.connect_ex(("127.0.0.1", FORWARD)) == 0
        raise AssertionError(f"{error}: local forward listening={forward_open}, controller exit={process.poll()}, "
                             f"peer windows={len(windows())}") from error


def windows():
    return [row.split()[0] for row in cmd(["wmctrl", "-l"]).splitlines() if "127.0.0.1" in row]


def disconnect():
    wait_for("Linux peer window did not open", lambda: bool(windows()))
    win, = windows()
    cmd(["wmctrl", "-ic", win])
    wait_for("Linux peer window did not disconnect", lambda: not established(FORWARD), seconds=20)
