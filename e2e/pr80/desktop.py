"""Start independent X11 desktops and packaged RustDesk processes."""

import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import pwd
import re
import select
import signal
import socket
import subprocess
import sys
import time

from fixture import HOST_SIZE, MARKER_HALF_SIZE, MARKERS, make_cursor
from x11 import color_regions, cursor_image, frame, window_scaling


PORT = 21118
ADDRESS = f"127.0.0.1:{PORT}"
VIEWER_SIZE = (2160, 1080)
WAIT_SECONDS = 28
POLL_SECONDS = 0.12
SETUP_TIMEOUT = 10
STOP_TIMEOUT = 5
FRAME_TOLERANCE = 32
MARKER_SCALE_ERROR = 0.04
MARKER_SIZE_ERROR = 6
BORDER = 20
USER_PREFIX = "pr80-"
SESSION_BUS_FILE = "pr80-session-bus"
REMOTE_WINDOW_TITLE = "Remote Desktop - RustDesk"


class Blocked(RuntimeError):
    pass


def run(*args, **options):
    return subprocess.run(args, check=True, timeout=SETUP_TIMEOUT, **options)


def wait_for(reason, probe, timeout=WAIT_SECONDS):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value is not None and value is not False:
            return value
        time.sleep(POLL_SECONDS)
    raise AssertionError(reason)


def case_user(role):
    return pwd.getpwnam(f"{USER_PREFIX}{role}")


def reserve_users():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise Blocked("Isolated peer accounts must be created on an ephemeral GitHub runner")
    for role in ("host", "viewer"):
        run("sudo", "-n", "useradd", "--no-create-home", "--shell", "/bin/sh", f"{USER_PREFIX}{role}")


def stop(process, privileged):
    if process.poll() is not None:
        return
    if privileged:
        run("sudo", "-n", "kill", "-TERM", "--", f"-{process.pid}")
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        if privileged:
            run("sudo", "-n", "kill", "-KILL", "--", f"-{process.pid}")
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=STOP_TIMEOUT)


def start(resources, args, log, **options):
    file = resources.enter_context(log.open("ab"))
    process = subprocess.Popen(args, stdout=file, stderr=file, start_new_session=True, **options)
    resources.callback(stop, process, args[0] == "sudo")
    return process


def capture_log(path):
    return path.read_text(errors="replace") if path.exists() else ""


def center(box):
    x1, y1, x2, y2 = box
    return ((x1 + x2) // 2, (y1 + y2) // 2)


def video_markers(image):
    regions = [list(color_regions(image, color, FRAME_TOLERANCE)) for _, color in MARKERS]
    candidates = []
    for first in regions[0]:
        for second in regions[1]:
            error = marker_error(first, second)
            if error is not None:
                candidates.append((error, [center(first), center(second)]))
    return min(candidates)[1] if candidates else None


def marker_error(first, second):
    origin, target = [marker[0] for marker in MARKERS]
    dx, dy = (b - a for a, b in zip(center(first), center(second)))
    horizontal, vertical = dx / (target[0] - origin[0]), dy / (target[1] - origin[1])
    if min(horizontal, vertical) <= 0 or abs(horizontal - vertical) > MARKER_SCALE_ERROR:
        return None
    expected = horizontal * 2 * MARKER_HALF_SIZE
    dimensions = [(r - l, b - t) for l, t, r, b in (first, second)]
    errors = [abs(expected - size) for pair in dimensions for size in pair]
    return sum(errors) if max(errors) <= MARKER_SIZE_ERROR else None


class Desktop:
    def __init__(self, directory, role, dpi, *, source_size=HOST_SIZE, publish_xsettings=True, resizable=False):
        self.directory = directory / role
        self.role = role
        self.density = dpi // 100
        self.publish_xsettings = publish_xsettings
        self.resizable = resizable
        self.size = source_size if role == "host" else VIEWER_SIZE
        self.config = self.directory / "config" / "rustdesk"
        self.log = self.directory / "rustdesk.log"
        self.resources = ExitStack()

    def __enter__(self):
        try:
            self.start_display()
        except Exception:
            self.resources.close()
            raise
        return self

    def __exit__(self, *error):
        return self.resources.__exit__(*error)

    def start_display(self):
        self.config.mkdir(parents=True)
        for folder in ("home", "tmp", "runtime"):
            (self.directory / folder).mkdir(mode=0o700)
        reader, writer = os.pipe()
        try:
            size = f"{self.size[0]}x{self.size[1]}"
            # Xephyr exposes RandR modes inside a private parent display.
            server = (["xvfb-run", "-a", "-s", f"-screen 0 {size}x24 -nolisten tcp",
                       "Xephyr", "-resizeable", "-screen", size] if self.resizable
                      else ["Xvfb", "-screen", "0", f"{size}x24"])
            xvfb = start(self.resources, [*server, "-displayfd", str(writer), "-ac", "-noreset", "-nolisten", "tcp"],
                         self.directory / "xvfb.log", pass_fds=(writer,))
        finally:
            os.close(writer)
        with os.fdopen(reader) as display:
            if not select.select([display], [], [], SETUP_TIMEOUT)[0]:
                raise Blocked("Xvfb did not report a display")
            number = display.readline().strip()
        if not number.isdigit() or xvfb.poll() is not None:
            raise Blocked("Xvfb could not allocate a private display")
        self.display = f":{number}"
        self.env = dict(os.environ, DISPLAY=self.display, GDK_BACKEND="x11", GDK_SCALE=str(self.density))
        if self.publish_xsettings:
            settings = self.directory / "xsettings"
            settings.write_text(f"Gdk/WindowScalingFactor {self.density}\n")
            self.tool(["xsettingsd", "-c", settings], "xsettings.log")
        self.tool(["openbox", "--sm-disable"], "openbox.log")
        try:
            if self.publish_xsettings:
                wait_for("XSETTINGS did not apply the requested DPI",
                         lambda: window_scaling(self.display) == self.density, SETUP_TIMEOUT)
            wait_for("Openbox did not register the window manager", self.has_window_manager, SETUP_TIMEOUT)
        except AssertionError as error:
            raise Blocked(str(error)) from error

    def has_window_manager(self):
        prop = run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK", env=self.env, capture_output=True, text=True)
        return "window id # 0x" in prop.stdout

    def tool(self, args, log):
        return start(self.resources, args, self.directory / log, env=self.env)

    def configure(self, password, *, texture_render=None):
        options = "custom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\nenable-check-update = 'N'\n"
        if self.role == "host":
            (self.config / "RustDesk.toml").write_text(f"password = '{password}'\n")
            options += "direct-server = 'Y'\napprove-mode = 'password'\nverification-method = 'use-permanent-password'\n"
        (self.config / "RustDesk2.toml").write_text(f"[options]\n{options}")
        local = ("[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n"
                 "enable-open-new-connections-in-tabs = 'N'\nenable-confirm-closing-tabs = 'N'\n")
        if texture_render is not None:
            local += f"use-texture-render = '{'Y' if texture_render else 'N'}'\n"
        (self.config / "RustDesk_local.toml").write_text(local)

    def peer_options(self, case, address=ADDRESS, show=False, *, scroll_style="scrollbar"):
        peers = self.config / "peers"
        peers.mkdir(exist_ok=True)
        name = "base64_" + base64.b64encode(address.encode()).decode() + ".toml"
        style = "custom" if case.view.startswith("custom") else case.view
        percent = case.view.removeprefix("custom") if style == "custom" else "75"
        zoom = "Y" if case.zoom else ""
        remote = "true" if show else "false"
        (peers / name).write_text(f"view_style = '{style}'\nscroll_style = '{scroll_style}'\n"
                                  f"show_remote_cursor = {remote}\n[options]\n"
                                  f"zoom-cursor = '{zoom}'\n[ui_flutter]\ncustom_scale_percent = '{percent}'\n"
                                  "[info]\nplatform = 'Linux'\n")
        if style != "custom":
            (self.config / "RustDesk_default.toml").write_text(f"[options]\nview_style = '{style}'\n")

    def launch(self, binary, *args, shared_session=False):
        user = case_user(self.role)
        for name in ("home", "config", "tmp", "runtime"):
            run("sudo", "-n", "chown", "-R", f"{user.pw_uid}:{user.pw_gid}", self.directory / name)
        env = self.app_environment(user.pw_name)
        # Sharing the host network and abstract X11 socket keeps direct access local. The
        # mount namespace also isolates the old peer's non-UID-qualified RustDesk IPC path.
        script = 'mount --bind "$1" /tmp && chmod 1777 /tmp && shift && exec "$@"'
        peer_command = self.session_command(user.pw_name, shared_session=shared_session)
        command = ["sudo", "-n", "unshare", "--mount", "--pid", "--fork", "--kill-child=KILL",
                   "/bin/sh", "-ec", script, "pr80", self.directory / "tmp", "setpriv",
                   f"--reuid={user.pw_uid}", f"--regid={user.pw_gid}", "--init-groups",
                   "env", "-i", *env, *peer_command, binary, *args]
        return start(self.resources, command, self.log)

    def session_command(self, username, *, shared_session):
        if shared_session:
            path = self.directory / "runtime" / SESSION_BUS_FILE
            address = run("sudo", "-n", "-u", username, "cat", path, capture_output=True, text=True).stdout.strip()
            if not address:
                raise AssertionError("The original controller session did not publish its D-Bus address")
            return [f"DBUS_SESSION_BUS_ADDRESS={address}"]
        publish = f'printf "%s\\n" "$DBUS_SESSION_BUS_ADDRESS" > "$XDG_RUNTIME_DIR/{SESSION_BUS_FILE}"\nexec "$@"'
        return ["dbus-run-session", "--", "/bin/sh", "-ec", publish, "pr80-session"]

    def app_environment(self, username):
        return [f"DISPLAY={self.display}", f"HOME={self.directory / 'home'}", f"USER={username}",
                f"LOGNAME={username}", f"XDG_CONFIG_HOME={self.directory / 'config'}",
                f"XDG_RUNTIME_DIR={self.directory / 'runtime'}", f"GDK_SCALE={self.density}",
                "GDK_BACKEND=x11", "XDG_SESSION_TYPE=x11", "RUSTDESK_FORCED_DISPLAY_SERVER=x11",
                "LIBGL_ALWAYS_SOFTWARE=1", "NO_AT_BRIDGE=1", "LANG=C.UTF-8", "PATH=/usr/bin:/bin"]

    def xdo(self, *args):
        return run("xdotool", *map(str, args), env=self.env, capture_output=True, text=True).stdout.strip()

    def start_fixture(self, shape):
        self.shape(shape)
        self.tool([sys.executable, Path(__file__).with_name("fixture.py"), self.directory, str(self.density)], "fixture.log")
        self.xdo("mousemove", *MARKERS[0][0])
        self.source_cursor(shape)

    def shape(self, shape):
        path = self.directory / "shape.next"
        path.write_text(shape)
        path.replace(self.directory / "shape")

    def source_cursor(self, shape):
        expected = make_cursor(shape, self.density)

        def matching():
            actual = cursor_image(self.display)
            if actual.hotspot == expected.hotspot and actual.image.tobytes() == expected.image.tobytes():
                return actual
            return None

        return wait_for(f"Receiver did not expose source {shape} at DPR {self.density}", matching)

    def input_events(self):
        path = self.directory / "input.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line.endswith("}")]

    def windows(self):
        root = run("xprop", "-root", "_NET_CLIENT_LIST_STACKING", env=self.env, capture_output=True, text=True)
        return re.findall(r"0x[0-9a-f]+", root.stdout)

    def remote_windows(self):
        listing = run("wmctrl", "-l", env=self.env, capture_output=True, text=True).stdout if self.windows() else ""
        return [hex(int(line.split(maxsplit=1)[0], 16)) for line in listing.splitlines()
                if line.endswith(REMOTE_WINDOW_TITLE)]

    def fit_window(self, window, size, origin=(BORDER, BORDER)):
        run("wmctrl", "-ir", window, "-b", "remove,fullscreen", env=self.env)
        run("wmctrl", "-ir", window, "-b", "remove,maximized_vert,maximized_horz", env=self.env)
        self.xdo("windowactivate", "--sync", window)
        self.xdo("windowmove", "--sync", window, *origin)
        self.xdo("windowsize", "--sync", window, *size)

    def window_bounds(self, window):
        geometry = run("xwininfo", "-id", window, env=self.env, capture_output=True, text=True).stdout
        x, y, width, height = (int(re.search(pattern, geometry)[1]) for pattern in (
            r"Absolute upper-left X:\s*(-?\d+)", r"Absolute upper-left Y:\s*(-?\d+)",
            r"Width:\s*(\d+)", r"Height:\s*(\d+)"))
        return (x, y, x + width, y + height)

    def visible_frame(self, window):
        box = self.window_bounds(window)
        image = frame(self.display, box)
        points = video_markers(image)
        return (box, image, points) if points else None


def listening(address=ADDRESS):
    host, port = address.rsplit(":", 1)
    with socket.socket() as sock:
        sock.settimeout(POLL_SECONDS)
        return sock.connect_ex((host, int(port))) == 0
