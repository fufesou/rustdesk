"""Read only display-state metadata as the disposable GDM user on a blank console."""
import os
from pathlib import Path
import pwd
import subprocess
import sys

import dbus


def shell_bus():
    uid = os.geteuid()
    assert pwd.getpwuid(uid).pw_name == "gdm"
    shell = subprocess.check_output(["pgrep", "-x", "-u", str(uid), "gnome-shell"], text=True)
    entries = Path(f"/proc/{int(shell)}/environ").read_bytes().split(b"\0")
    address, = [item.split(b"=", 1)[1] for item in entries if item.startswith(b"DBUS_SESSION_BUS_ADDRESS=")]
    return dbus.bus.BusConnection(address.decode())


def inspect(bus, name, properties):
    if not bus.name_has_owner(name):
        print("GDM display probe:", name, "not owned")
        return
    obj = bus.get_object(name, "/" + name.replace(".", "/"), introspect=False)
    try:
        values = obj.GetAll(name, dbus_interface="org.freedesktop.DBus.Properties", timeout=3)
        print("GDM display probe:", name, "responded")
        for key in properties:
            if key in values:
                print("GDM display probe:", key, int(values[key]))
        if name == "org.gnome.Mutter.DisplayConfig":
            _, physical, logical, _ = obj.GetCurrentState(dbus_interface=name, timeout=3)
            print("GDM display probe: physical and logical monitors", len(physical), len(logical))
    except dbus.DBusException as error:
        print("GDM display probe:", name, error.get_dbus_name())


def inspect_journal(current_only):
    import json
    import re
    from collections import Counter

    signals = re.compile(
        r"JS ERROR|Error (?:looking up|opening|reading|initializing|registering)|Failed to "
        r"(?:start|activate|register|connect|stop|post|create|acquire|set|initialize|open|bind)"
        r"|[Tt]imed out|[Tt]imeout|NoReply|GNOME Shell started|[Ss]tarting GNOME Shell|[Rr]eset by peer|"
        r"GdmDisplay|[Ss]ession never registered|[Nn]ot responding|[Nn]o reply|"
        r"TypeError|ReferenceError|[A-Za-z_.]{1,48} is (?:not a function|null|undefined)|"
        r"org\.(?:gnome|freedesktop)\.[A-Za-z.]+|(?:[A-Za-z0-9_]+/){1,3}[A-Za-z0-9_.-]+\.js:[0-9]+"
    )
    uid = str(pwd.getpwnam("gdm").pw_uid)
    current = subprocess.check_output(["pgrep", "-x", "-u", uid, "gnome-shell"], text=True).split()
    print("GDM display probe: active greeter shell count", len(current))
    raw = subprocess.check_output(["journalctl", "-b", "--since", "150 seconds ago", "--no-pager",
                                   "-o", "json", "--output-fields=MESSAGE,_COMM,_UID,_PID"])
    rows = Counter()
    for line in raw.splitlines():
        record = json.loads(line)
        name = record.get("_COMM", "")
        if name not in ("gnome-shell", "gnome-session-b", "gdm3", "gdm", "dbus-daemon",
                        "systemd", "gdm-session-wor", "gdm-wayland-ses", "rustdesk", "gsd-power"):
            continue
        role = "greeter" if record.get("_UID") == uid else "system" if record.get("_UID") == "0" else "user"
        if name == "gnome-shell" and role == "greeter":
            role = "current" if record.get("_PID") in current else "previous"
        if current_only and role != "current":
            continue
        message = record.get("MESSAGE", "")
        if not isinstance(message, str):
            continue
        parts = signals.findall(message)
        if parts and (name == "gnome-shell" or any("." not in part for part in parts)):
            rows[role, name, " ".join(dict.fromkeys(parts))] += 1
    for (role, name, tags), count in rows.items():
        print(f"GDM event: {role} {name} {tags} ({count})")


if sys.argv[1:] in (["journal"], ["current"]):
    inspect_journal(sys.argv[1] == "current")
    sys.exit(0)

bus = shell_bus()
inspect(bus, "org.gnome.SessionManager", ("SessionIsActive",))
inspect(bus, "org.gnome.Shell", ("OverviewActive",))
inspect(bus, "org.gnome.Mutter.DisplayConfig", ("PowerSaveMode",))
