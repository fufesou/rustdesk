"""Exercise the packaged Linux peers in separate native X11 and Wayland sessions."""
import json
import os
import signal
import subprocess
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

import desktop
import linux_disconnect
import linux_images
from common import PASSWORD, PORT, TEMP, cmd, host_configs, peer_name, peer_profile, record, summary, wait_for

TARGET = f"127.0.0.1:{PORT}"
SECOND_TARGET = f"127.0.0.2:{PORT}"
WAYLAND_ACCOUNT = "rdclipboard"
WINDOW_TIMEOUT = 65
RETENTION_SECONDS = 3
X11_READ = "from desktop import Gdk, Gtk; print(Gtk.Clipboard.get(Gdk.SELECTION_{}).wait_for_text() or '')"
LOG_COUNT = (
    "from pathlib import Path; "
    "import sys; "
    "logs = Path.home().joinpath('.local/share/logs/RustDesk', sys.argv[1]).glob('*.log'); "
    "print(sum(log.read_text(errors='replace').count(sys.argv[2]) for log in logs))"
)
CLIPBOARD = "clipboard"
PRIMARY = "primary"
LEGACY_BINARY = TEMP / "legacy-desktop/usr/share/rustdesk/rustdesk"


def tree_nodes(root):
    yield root
    for key in ("nodes", "floating_nodes"):
        for child in root[key]:
            yield from tree_nodes(child)


@dataclass(frozen=True)
class Peer:
    name: str
    home: Path
    prefix: tuple = ()
    binary: Path = field(default=desktop.BINARY, kw_only=True)

    def run(self, *args, data=None):
        return cmd([*self.prefix, *args], data=data)

    def write(self, path, content):
        dest = self.home / ".config/rustdesk" / path
        self.run("mkdir", "-p", dest.parent)
        self.run("sh", "-c", "umask 077; cat > \"$1\"", "sh", dest, data=content)

    def app(self, *args):
        with (TEMP / f"{self.name}-{args[0][2:]}.log").open("a") as log:
            return subprocess.Popen([*self.prefix, self.binary, *args], stdout=log, stderr=log)

    def session_count(self):
        return int(self.run("/usr/bin/python3", "-c", LOG_COUNT, "flutter_ffi", "handle_peer_info :"))

    def offer(self, *args, data=None):
        # The selection owner inherits stdout and stderr after the copy command forks.
        with (TEMP / f"{self.name}-clipboard.log").open("a") as log:
            subprocess.run([*self.prefix, *args], input=data, encoding="utf-8" if isinstance(data, str) else None,
                           stdout=log, stderr=log, check=True, timeout=10)

    def put(self, value, selection=CLIPBOARD):
        if self.name == "Wayland":
            args = ("wl-copy", "--primary") if selection == PRIMARY else ("wl-copy",)
            self.offer(*args, "--", value)
        else:
            self.offer("xclip", "-selection", selection, "-in", data=value)
        self.expect(value, selection)

    def paste(self, selection):
        if self.name == "X11":
            return self.run("/usr/bin/python3", "-c", X11_READ.format(selection.upper()))
        args = [*self.prefix, "wl-paste", "--no-newline", "--type", "text"]
        if selection == PRIMARY:
            args.append("--primary")
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return result.stdout
        if result.stderr.strip() == "Nothing is copied":
            return ""
        raise RuntimeError(f"Wayland native paste failed: {result.stderr.strip()}")

    def expect(self, value, selection=CLIPBOARD):
        wait_for(f"{self.name} {selection} failed to paste {value!r}", lambda: self.paste(selection) == value)

    def clear(self):
        if self.name == "Wayland":
            self.offer("wl-copy", "--clear")
        else:
            desktop.clear()
        self.expect("")

    def windows(self, target=TARGET):
        if self.name == "Wayland":
            tree = json.loads(self.run("swaymsg", "-t", "get_tree", "-r"))
            return [str(node["id"]) for node in tree_nodes(tree) if target in (node["name"] or "")]
        return [line.split()[0] for line in self.run("wmctrl", "-l").splitlines() if target in line]

    def close(self, target=TARGET):
        window, = self.windows(target)
        if self.name == "Wayland":
            self.run("swaymsg", f"[con_id={window}] kill")
        else:
            self.run("wmctrl", "-ic", window)
        wait_for("Controller did not close the direct session", lambda: not connected(target))

    def interrupt(self, process):
        if not connected(TARGET):
            raise AssertionError("The direct RustDesk connection closed before the interruption")
        process.kill()
        if process.wait(timeout=12) != -signal.SIGKILL:
            raise AssertionError("The controller did not exit through the forced interruption")
        wait_for("The forced controller exit did not tear down the TCP connection", lambda: not connected(TARGET))


def stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=12)


def wayland_peer():
    home = Path(os.environ["CLIPBOARD_WAYLAND_HOME"])
    command = ("sudo", "-H", "-u", WAYLAND_ACCOUNT, "--")
    ready = home / "session-ready"
    wait_for("Native Wayland session did not start",
             lambda: subprocess.run([*command, "test", "-s", ready], check=False).returncode == 0)
    bus, socket = cmd([*command, "cat", ready]).splitlines()
    env = {
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_RUNTIME_DIR": str(home / "session"),
        "XDG_CURRENT_DESKTOP": "sway",
        "XDG_SESSION_TYPE": "wayland",
        "RUSTDESK_FORCED_DISPLAY_SERVER": "wayland",
        "GDK_BACKEND": "wayland",
        "WAYLAND_DISPLAY": "wayland-1",
        "SWAYSOCK": socket,
        "DBUS_SESSION_BUS_ADDRESS": bus,
        "LIBGL_ALWAYS_SOFTWARE": "1",
    }
    settings = tuple(f"{name}={value}" for name, value in env.items())
    return Peer("Wayland", home, (*command, "env", "-u", "DISPLAY", *settings))


def connected(target):
    host, port = target.rsplit(":", 1)
    return bool(cmd(["ss", "-Htn", "state", "established", f"( dst {host} and dport = :{port} )"]))


def connect(controller, profile, target=TARGET):
    previous = controller.session_count()
    controller.write("peers/" + peer_name(target), profile)
    process = controller.app("--connect", target, "--password", PASSWORD)
    try:
        wait_for(f"{controller.name} did not open an authenticated clipboard session",
                 lambda: bool(controller.windows(target)) and connected(target)
                 and controller.session_count() > previous, WINDOW_TIMEOUT)
    except BaseException:
        stop(process)
        raise
    return process


def live_clears(controller, host):
    process = connect(controller, peer_profile(None, platform="Linux"))
    try:
        for source, target in ((controller, host), (host, controller)):
            source.put("RD-QA-" + source.name)
            target.expect("RD-QA-" + source.name)
            source.clear()
            target.expect("")
            source.put("RD-QA-after-clear-" + source.name)
            target.expect("RD-QA-after-clear-" + source.name)
            record(f"{source.name} live clear and recopy reach {target.name} with {host.name} hosting")
        controller.close()
    finally:
        stop(process)


def cleanup(controller, host, *, enabled, restriction=None):
    process = connect(controller, peer_profile(enabled, platform="Linux", sync=False))
    try:
        host.put("RD-QA-host-clipboard")
        host.put("RD-QA-host-primary", PRIMARY)
        controller.put("RD-QA-controller-clipboard")
        host.expect("RD-QA-host-clipboard")
        controller.close()
        clears = enabled and restriction is None
        if clears:
            host.expect("")
            host.expect("", PRIMARY)
        else:
            deadline = time.monotonic() + RETENTION_SECONDS
            while time.monotonic() < deadline:
                if host.paste(CLIPBOARD) != "RD-QA-host-clipboard" or host.paste(PRIMARY) != "RD-QA-host-primary":
                    raise AssertionError(f"{host.name} lost a selection after disconnect with {restriction or 'cleanup off'}")
        controller.expect("RD-QA-controller-clipboard")
        result = restriction or f"cleanup {enabled}"
        record(f"{host.name} host disconnect, {result}: verified CLIPBOARD, PRIMARY and controller copy")
    finally:
        stop(process)


@contextmanager
def hosting(host, denied=None):
    configs = host_configs()
    if denied:
        options = configs["RustDesk2.toml"].replace(f"enable-{denied} = 'Y'\n", "")
        configs["RustDesk2.toml"] = options + f"access-mode = 'custom'\nenable-{denied} = 'N'\n"
    for name, content in configs.items():
        host.write(name, content)
    server = host.app("--server")
    try:
        wait_for(f"{host.name} did not start its direct listener", desktop.listening, WINDOW_TIMEOUT)
        yield
    finally:
        stop(server)


def pair(controller, host):
    with hosting(host):
        live_clears(controller, host)
        cleanup(controller, host, enabled=False)
        cleanup(controller, host, enabled=True)


def images(controller, host):
    with hosting(host):
        process = connect(controller, peer_profile(True, platform="Linux"))
        try:
            linux_images.roundtrip(controller, host)
        finally:
            stop(process)


def interrupted_wayland(controller, host):
    with hosting(host):
        profile = peer_profile(True, platform="Linux")
        linux_disconnect.interrupt_and_reconnect(controller, host, partial(connect, controller, profile))


def concurrent_sessions(controller, host):
    options = host_configs()["RustDesk_local.toml"]
    controller.write("RustDesk_local.toml", options + "enable-open-new-connections-in-tabs = 'N'\n")
    controller.write("RustDesk_default.toml", "[options]\nclear-clipboard-on-disconnect = 'Y'\n")
    with hosting(host), ExitStack() as sessions:
        closing = connect(controller, peer_profile(None, platform="Linux", sync=False))
        sessions.callback(stop, closing)
        remaining = connect(controller, peer_profile(False, platform="Linux"), SECOND_TARGET)
        sessions.callback(stop, remaining)
        controller.put("RD-QA-other-session")
        host.expect("RD-QA-other-session")
        controller.close()
        host.expect("")
        controller.expect("RD-QA-other-session")
        controller.put("RD-QA-other-session-recopy")
        host.expect("RD-QA-other-session-recopy")
        controller.close(SECOND_TARGET)
        host.expect("RD-QA-other-session-recopy")
        record("Inherited cleanup leaves the concurrent session intact and its per-peer opt-out preserves the host copy")


def compatibility(controller, x11):
    for permission in ("clipboard", "keyboard"):
        with hosting(x11, denied=permission):
            cleanup(controller, x11, enabled=True, restriction=f"host {permission} denied")
    legacy = replace(x11, binary=LEGACY_BINARY)
    with hosting(legacy):
        cleanup(controller, legacy, enabled=True, restriction="released 1.5.4 host retains its clipboard")
    concurrent_sessions(controller, x11)


def run():
    print(f"::add-mask::{PASSWORD}", flush=True)
    try:
        x11 = Peer("X11", Path(os.environ["CLIPBOARD_X11_HOME"]))
        wayland = wayland_peer()
        cases = {
            "wayland-to-x11": partial(pair, wayland, x11),
            "x11-to-wayland": partial(pair, x11, wayland),
            "image-clipboard": partial(images, x11, wayland),
            "interrupted-wayland": partial(interrupted_wayland, x11, wayland),
            "compatibility": partial(compatibility, wayland, x11),
        }
        cases[os.environ["CLIPBOARD_LINUX_CASE"]]()
    finally:
        summary()


if __name__ == "__main__":
    run()
