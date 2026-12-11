"""Change the scale of an actual output on a private, software-rendered Mutter."""

import os
from pathlib import Path
import subprocess
import sys

from gi.repository import Gio, GLib


BUS = "org.gnome.Mutter.DisplayConfig"
SOCKET = "pr80-wayland"
TEST = "platform::linux::cursor::pr80_wayland_test::live_mutter_output_density"
PRIMARY = (2560, 1440)
SECONDARY = (1280, 960)
LOGICAL_LAYOUT = 1
TEMPORARY_CONFIG = 1


def set_scale(primary_scale):
    proxy = Gio.DBusProxy.new_for_bus_sync(Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
                                           BUS, "/org/gnome/Mutter/DisplayConfig", BUS, None)
    serial, monitors, _, _ = proxy.GetCurrentState()
    outputs = {}
    for identity, modes, _ in monitors:
        active, = [mode for mode in modes if mode[-1].get("is-current")]
        outputs[tuple(active[1:3])] = (identity[0], active)
    if outputs.keys() != {PRIMARY, SECONDARY}:
        raise RuntimeError(f"Unexpected Mutter output modes: {list(outputs)}")
    layout = []
    x = 0
    for size, scale in ((PRIMARY, primary_scale), (SECONDARY, 1.0)):
        connector, mode = outputs[size]
        if scale not in mode[5]:
            raise RuntimeError(f"{connector} does not advertise scale {scale}: {mode[5]}")
        layout.append((x, 0, scale, 0, size == PRIMARY, [(connector, mode[0], {})]))
        x += int(size[0] / scale)
    proxy.ApplyMonitorsConfig("(uua(iiduba(ssa{sv}))a{sv})", serial, TEMPORARY_CONFIG, layout,
                              {"layout-mode": GLib.Variant("u", LOGICAL_LAYOUT)})


def run(binary):
    subprocess.run(["gsettings", "set", "org.gnome.mutter", "experimental-features",
                    "['scale-monitor-framebuffer']"], check=True)
    command = ["mutter", "--headless", "--wayland", "--no-x11", "--wayland-display", SOCKET]
    for width, height in (PRIMARY, SECONDARY):
        command.extend(("--virtual-monitor", f"{width}x{height}"))
    with subprocess.Popen(command) as compositor:
        try:
            subprocess.run(["gdbus", "wait", "--session", "--timeout", "10", BUS], check=True)
            env = dict(os.environ, WAYLAND_DISPLAY=SOCKET, PR80_WAYLAND_CONFIG=str(Path(__file__).resolve()))
            result = subprocess.run([binary, TEST, "--exact", "--ignored", "--nocapture"], env=env,
                                    timeout=60, text=True, stdout=subprocess.PIPE)
            print(result.stdout, flush=True)
            result.check_returncode()
            if "1 passed; 0 failed" not in result.stdout:
                raise AssertionError("The native Wayland cursor test did not run")
        finally:
            compositor.terminate()
            compositor.wait(timeout=5)


if __name__ == "__main__":
    if sys.argv[1] == "set":
        set_scale(float(sys.argv[2]))
    else:
        run(sys.argv[1])
