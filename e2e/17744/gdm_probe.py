"""Inspect only the disposable guest's login screen before entering a password."""
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

import dbus

ACCESS = "org.a11y.atspi.Accessible"
ROOT = "/org/a11y/atspi/accessible/root"
SAMPLES = {"-/yz@": "exact", 'ß-zy"': "US positions", "rdtester": "account", "": "empty"}


def environment(pid):
    entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    return dict(item.split(b"=", 1) for item in entries if b"=" in item)


def describe_listener(env, shell):
    for name in (b"WAYLAND_DISPLAY", b"DBUS_SESSION_BUS_ADDRESS", b"DISPLAY", b"XAUTHORITY"):
        state = "absent" if not env.get(name) else "matches" if env[name] == shell.get(name) else "other"
        print("Greeter listener", name.decode(), state)


def inspect(node, stage):
    role = str(node.GetRoleName(dbus_interface=ACCESS, timeout=2))
    if role not in ("text", "entry", "password text"):
        return
    states = int(node.GetState(dbus_interface=ACCESS, timeout=2)[0])
    focused = bool(states & (1 << 12))
    visible = bool(states & (1 << 25))
    if not focused:
        return
    status = "unchecked"
    if focused and role != "password text" and stage == "sample":
        value = str(node.GetText(0, -1, dbus_interface="org.a11y.atspi.Text", timeout=2))
        status = SAMPLES.get(value, "other")
    print(f"GDM field: {role} focused={focused} visible={visible} sample={status}")


def inspect_fields(bus, stage):
    registry = bus.get_object("org.a11y.atspi.Registry", ROOT, introspect=False)
    pending = list(registry.GetChildren(dbus_interface=ACCESS, timeout=2))
    print("GDM accessible applications:", len(pending))
    visited = set()
    while pending:
        address, path = pending.pop()
        if (address, path) in visited:
            continue
        visited.add((address, path))
        obj = bus.get_object(address, path, introspect=False)
        inspect(obj, stage)
        pending.extend(obj.GetChildren(dbus_interface=ACCESS, timeout=2))
    print("GDM accessible nodes:", len(visited))


def layout_diagnostics(uid):
    directory = Path(pwd.getpwuid(uid).pw_dir) / ".local/share/logs/RustDesk"
    errors = r"Cannot connect to Xwayland|environment variable not found|Failed to connect to socket|Cannot determine the active XKB group|Cannot autolaunch D-Bus|Failed to activate service|Uinput layout unavailable"
    matches = []
    for log in directory.rglob("*.log"):
        matches.extend(re.findall(errors, log.read_text(errors="replace")))
    print("GDM layout messages:", {key: matches.count(key) for key in sorted(set(matches))})


def system_keyboard():
    endpoint = "org.freedesktop.locale1"
    localed = dbus.SystemBus().get_object(endpoint, "/org/freedesktop/locale1", introspect=False)
    props = localed.GetAll(endpoint, dbus_interface="org.freedesktop.DBus.Properties", timeout=3)
    layout = str(props["X11Layout"])
    print("GDM system keyboard: German" if layout == "de" else "GDM system keyboard: other")
    print("GDM system keyboard fields present:",
          all(key in props for key in ("X11Model", "X11Layout", "X11Variant", "X11Options")))


def main(stage):
    uid = os.geteuid()
    assert pwd.getpwuid(uid).pw_name in ("gdm", "gdm-greeter")
    shell_pid = subprocess.check_output(["pgrep", "-u", str(uid), "-x", "gnome-shell"], text=True).strip()
    shell = environment(int(shell_pid))
    print("GDM observation:", stage)
    if stage == "start":
        describe_listener(environment(int(sys.argv[2])), shell)
        print("Greeter sockets:", sum(sock.is_socket() for sock in Path(f"/run/user/{uid}").glob("wayland-*")))
    if stage == "ready":
        layout_diagnostics(uid)
        system_keyboard()
    session = dbus.bus.BusConnection(shell[b"DBUS_SESSION_BUS_ADDRESS"].decode())
    print("GNOME Shell on GDM bus:", bool(session.name_has_owner("org.gnome.Shell")))
    sockets = [s for s in Path(f"/run/user/{uid}/at-spi").glob("bus*") if s.is_socket()]
    print("GDM accessibility sockets:", len(sockets))
    for sock in sockets:
        inspect_fields(dbus.bus.BusConnection(f"unix:path={sock}"), stage)


try:
    main(sys.argv[1])
except dbus.DBusException as error:
    print("GDM inspection error:", error.get_dbus_name())
    sys.exit(1)
