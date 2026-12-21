"""Inspect only the disposable guest's login screen before entering a password."""
import os
from pathlib import Path
import pwd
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
    for name in (b"WAYLAND_DISPLAY", b"DBUS_SESSION_BUS_ADDRESS", b"DISPLAY"):
        state = "absent" if not env.get(name) else "matches" if env[name] == shell.get(name) else "other"
        print("Greeter listener", name.decode(), state)


def inspect(node, stage):
    role = str(node.GetRoleName(dbus_interface=ACCESS, timeout=2))
    if role not in ("text", "entry", "password text"):
        return
    states = int(node.GetState(dbus_interface=ACCESS, timeout=2)[0])
    focused = bool(states & (1 << 12))
    visible = bool(states & (1 << 25))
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


def main(stage):
    uid = os.geteuid()
    assert pwd.getpwuid(uid).pw_name in ("gdm", "gdm-greeter")
    shell_pid = subprocess.check_output(["pgrep", "-u", str(uid), "-x", "gnome-shell"], text=True).strip()
    shell = environment(int(shell_pid))
    if stage == "start":
        describe_listener(environment(int(sys.argv[2])), shell)
        print("Greeter sockets:", sum(sock.is_socket() for sock in Path(f"/run/user/{uid}").glob("wayland-*")))
    session = dbus.bus.BusConnection(shell[b"DBUS_SESSION_BUS_ADDRESS"].decode())
    print("GNOME Shell on GDM bus:", bool(session.name_has_owner("org.gnome.Shell")))
    a11y = session.get_object("org.a11y.Bus", "/org/a11y/bus", introspect=False)
    address = a11y.GetAddress(dbus_interface="org.a11y.Bus", timeout=2)
    inspect_fields(dbus.bus.BusConnection(address), stage)


try:
    main(sys.argv[1])
except dbus.DBusException as error:
    print("GDM inspection error:", error.get_dbus_name())
    sys.exit(1)
