"""Read only display-state metadata as the disposable GDM user on a blank console."""
import os
from pathlib import Path
import pwd
import subprocess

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


bus = shell_bus()
inspect(bus, "org.gnome.Shell", ("OverviewActive",))
inspect(bus, "org.gnome.Mutter.DisplayConfig", ("PowerSaveMode",))
