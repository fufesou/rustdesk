"""Drive a portable RustDesk host on a private GNOME desktop from a separate GTK display."""
import os
from pathlib import Path
import secrets
import subprocess as sp

from wayland import ROOT, SOCKET, offer, verify, wait_for

HOST = dict(os.environ, DISPLAY=os.environ["HOST_DISPLAY"], XAUTHORITY=os.environ["HOST_AUTH"])
WAYLAND = dict(HOST, WAYLAND_DISPLAY=SOCKET, GDK_BACKEND="wayland")


def launch(name, *args, env=WAYLAND):
    with (ROOT / name).open("wb") as log:
        return sp.Popen(args, env=env, stdout=log, stderr=log)


def activity(name, marker):
    return marker in (ROOT / name).read_text(errors="replace")


def service(name):
    names = sp.check_output([
        "gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
        "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"
    ], timeout=4, text=True)
    return f"'{name}'" in names


def desktop():
    comp = launch("mutter", "mutter", "--nested", "--wayland", "--no-x11",
                  "--wayland-display", SOCKET, env=HOST)
    wait_for(comp, lambda: service("org.gnome.Mutter.RemoteDesktop"), "Mutter")
    pw = launch("pw", "pipewire")
    wait_for(pw, lambda: (ROOT / "pipewire-0").is_socket(), "PipeWire")
    policy = launch("policy", "wireplumber", "--config-file=policy.conf")
    wait_for(policy, lambda: "WirePlumber" in sp.check_output(
        ["pw-cli", "ls", "Client"], text=True, timeout=5), "PipeWire policy")
    debug = dict(WAYLAND, WAYLAND_DEBUG="client")
    backend = launch("gnome", "/usr/libexec/xdg-desktop-portal-gnome", env=debug)
    wait_for(backend, lambda: service("org.freedesktop.impl.portal.desktop.gnome"), "GNOME portal")
    portal = launch("portal", "/usr/libexec/xdg-desktop-portal")
    wait_for(portal, lambda: service("org.freedesktop.portal.Desktop"), "Desktop portal")
    dest = ROOT / "destination"
    dest.mkdir()
    files = launch("files", "nautilus", "--new-window", str(dest), env=debug)
    wait_for(files, lambda: activity("files", "attach(wl_buffer"), "Wayland Nautilus")
    print("Verified the native Wayland desktop and portal")
    return dest


def grant_control(wait):
    def active():
        trace = (ROOT / "gnome").read_text(errors="replace")
        return 'set_title("Remote Desktop")' in trace and any(
            "wl_keyboard" in line and ".enter(" in line for line in trace.splitlines())

    wait("Remote Desktop prompt", active, 40)
    # Enable remote control and activate Share in the private Mutter display.
    sp.run(["xdotool", "key", "space", "sleep", "0.2", "key", "shift+Tab",
            "sleep", "0.2", "key", "Return"], env=HOST, check=True, timeout=5)
    print("Approved the GNOME Remote Desktop prompt")


def drop_point(viewer, command):
    win = command("xdotool", "search", "--sync", "--onlyvisible", "--name",
                  r"127\.0\.0\.1").splitlines()[-1]
    viewer.position(win, 360)
    bounds = dict(line.split("=") for line in
                  command("xdotool", "getwindowgeometry", "--shell", win).splitlines())
    point = tuple(int(bounds[p]) + int(bounds[s]) * 3 // 5 for p, s in
                  (("X", "WIDTH"), ("Y", "HEIGHT")))
    # A decoded frame can precede the interactive viewer. Confirm the actual drop surface.
    trace = ROOT / "files"
    offset = trace.stat().st_size
    command("xdotool", "mousemove", str(point[0] - 50), str(point[1]),
            "sleep", "0.25", "mousemove", "--sync", *map(str, point))
    viewer.wait_for("pointer in Nautilus", lambda: any(
        b"wl_pointer" in line and (b".motion(" in line or b".enter(" in line)
        for line in trace.read_bytes()[offset:].splitlines()))
    print("Verified the viewer pointer reached native Nautilus", point)
    return point


def session(dest):
    import x11_session as viewer
    from x11 import command

    launch("wm", "openbox", env=os.environ)
    password = secrets.token_hex(12)
    viewer.configure(password)
    source = ROOT / "source"
    expected = offer(source)
    os.environ["WAYLAND_DEBUG"] = "client"
    app = viewer.start()
    viewer.wait_for("portable direct service", lambda: ":21118" in command("ss", "-ltn"))
    assert app.poll() is None
    viewer.start("--connect", viewer.PORT, "--password", password)
    grant_control(viewer.wait_for)
    viewer.wait_for("login", lambda: "handle_peer_info :" in viewer.logs())
    assert all(marker in viewer.logs() for marker in ("has_file_drop", "is_wayland"))
    viewer.wait_for("video", lambda: "Received first video frame" in viewer.logs())
    print("Verified login, Wayland drop capability and first frame")
    point = drop_point(viewer, command)
    drag = viewer.drag([source / "bundle", source / "hello world.txt"], point)
    viewer.wait_for("native drop", lambda: activity("files", ".drop()"))
    viewer.wait_for("Nautilus copy", lambda: all(
        (dest / f.relative_to(source)).exists() for f in source.rglob("*")
    ) and "rustdesk-drop-" not in Path("/proc/self/mountinfo").read_text(), 45)
    verify(dest, expected)
    drag.destroy()
    print("Verified Flutter to Wayland with the RemoteDesktop portal")


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true" and ROOT.is_relative_to(os.environ["RUNNER_TEMP"])
    assert HOST["DISPLAY"] == ":96" and os.environ["DISPLAY"] == ":97"
    assert ROOT == Path(os.environ["XDG_RUNTIME_DIR"])
    os.environ["WAYLAND_DISPLAY"] = SOCKET
    try:
        session(desktop())
    except Exception:
        for name, markers in [
            ("gnome", ["Remote Desktop", "Screen Share", ".key(", ".destroy()"]),
            ("session.log", ["direct access", "Permission denied", "RdpInput mouse",
                             "Received first video frame", "File drop", "timed out",
                             ".set_maximized(", ".button(", ".start_drag(", ".target(",
                             ".dnd_finished(", ".cancelled(", "Unhandled Exception"]),
            ("files", ["wl_data_device", "wl_pointer", ".motion(", ".drop()", "text/uri-list"]),
        ]:
            if (ROOT / name).exists():
                log = (ROOT / name).read_text(errors="replace")
                print(name, {m: log.count(m) for m in markers})
        raise
