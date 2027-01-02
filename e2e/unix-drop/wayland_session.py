"""Drive a portable RustDesk host on a private GNOME desktop from a separate GTK display."""
import os
from pathlib import Path
import re
import secrets
import subprocess as sp

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib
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
    debug = dict(WAYLAND, WAYLAND_DEBUG="client", GTK_A11Y="atspi")
    backend = launch("gnome", "/usr/libexec/xdg-desktop-portal-gnome", env=debug)
    wait_for(backend, lambda: service("org.freedesktop.impl.portal.desktop.gnome"), "GNOME portal")
    portal = launch("portal", "/usr/libexec/xdg-desktop-portal")
    wait_for(portal, lambda: service("org.freedesktop.portal.Desktop"), "Desktop portal")
    dest = ROOT / "destination"
    dest.mkdir()
    files = launch("files", "nautilus", "--new-window", str(dest), env=debug)
    wait_for(files, lambda: activity("files", "attach(wl_buffer"), "Wayland Nautilus")
    print("Verified the native Wayland desktop and portal")
    launch("methods", "stdbuf", "-oL", "dbus-monitor", "--session", "--profile",
           "type='method_call',interface='org.freedesktop.portal.RemoteDesktop'",
           "type='method_call',interface='org.gnome.Mutter.RemoteDesktop.Session'")
    return dest


def controls(application):
    def descendants(node):
        yield node
        for i in range(node.get_child_count()):
            child = node.get_child_at_index(i)
            if child:
                yield from descendants(child)

    desk = Atspi.get_desktop(0)
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app and application in (app.get_name() or "").lower():
            yield from descendants(app)


def grant_control(wait):
    def find(role, name):
        return next((c for c in controls("xdg-desktop-portal-gnome")
                     if c.get_role() == role and c.get_name() == name), None)

    wait("Remote Desktop prompt", lambda: activity("gnome", 'set_title("Remote Desktop")'), 40)
    toggle = wait("remote interaction control", lambda: find(
        Atspi.Role.CHECK_BOX, "Allow Remote Interaction"))

    def checked():
        return toggle.get_state_set().contains(Atspi.StateType.CHECKED)

    if not checked():
        assert toggle.get_action_name(0) == "toggle" and toggle.do_action(0)
    wait("remote interaction enabled", checked)
    share = wait("Share button", lambda: find(Atspi.Role.PUSH_BUTTON, "Share"))
    assert share.get_action_name(0) == "click" and share.do_action(0)
    print("Approved the GNOME Remote Desktop prompt with remote interaction enabled")


def drop_point(viewer, command):
    win = command("xdotool", "search", "--sync", "--onlyvisible", "--name",
                  r"127\.0\.0\.1").splitlines()[-1]
    viewer.position(win, 360)
    bounds = dict(line.split("=") for line in
                  command("xdotool", "getwindowgeometry", "--shell", win).splitlines())
    point = tuple(int(bounds[p]) + int(bounds[s]) * 3 // 5 for p, s in
                  (("X", "WIDTH"), ("Y", "HEIGHT")))
    print("Drop point in the X11 viewer", point, bounds["WIDTH"], bounds["HEIGHT"])
    command("xdotool", "mousemove", str(point[0] - 50), str(point[1]),
            "sleep", "0.25", "mousemove", "--sync", *map(str, point))
    return point


def connect(viewer, password):
    # Otherwise --connect forwards to the Wayland host over its session bus.
    env = dict(os.environ, XDG_SESSION_TYPE="x11", RUSTDESK_FORCED_DISPLAY_SERVER="x11",
               RUST_LOG="info,librustdesk::ui_session_interface=debug")
    env.pop("WAYLAND_DISPLAY")
    env.pop("WAYLAND_DEBUG")
    with viewer.LOG.open("ab") as log:
        return sp.Popen(["dbus-run-session", "--", viewer.APP, "--connect", viewer.PORT,
                         "--password", password], cwd=viewer.APP.parent, env=env,
                        stdout=log, stderr=log)


def dismiss_copy_error(client, wait):
    def cancel():
        assert client.poll() is None, "Permission test stopped before Nautilus recovery"
        try:
            return next((c for c in controls("nautilus")
                         if c.get_role() == Atspi.Role.PUSH_BUTTON and c.get_name() == "Cancel"
                         and c.get_state_set().contains(Atspi.StateType.SHOWING)), None)
        except GLib.Error as error:
            removed = ("Object does not exist at path",
                       "No such interface “org.a11y.atspi.Accessible” on object at path")
            if error.domain != "atspi_error" or not error.message.startswith(removed):
                raise
            print("Nautilus removed an accessible object during the search, checking the live tree again")
            return None

    def closed():
        log = (ROOT / "files").read_text(errors="replace")
        return len(re.findall(r"xdg_toplevel[@#]\d+\.destroy\(", log))

    button = wait("Nautilus copy error", cancel, 10)
    before = closed()
    assert button.do_action(0), "Could not dismiss Nautilus copy error"
    wait("Nautilus copy error dismissed", lambda: closed() > before, 5)
    print("Dismissed Nautilus copy error before the next drag")
    trace = ROOT / "files"
    after = trace.stat().st_size
    client.stdin.write("dismissed\n")
    client.stdin.flush()

    def pointer_returned():
        events = trace.read_bytes()[after:]
        return re.search(rb"wl_pointer[@#]\d+\.motion\(", events)

    wait("Nautilus pointer motion after the error", pointer_returned, 5)
    print("Nautilus received pointer motion from the restored peer")
    client.stdin.write("ready\n")
    client.stdin.flush()


def permissions(viewer):
    case = "server::connection::wayland_permissions::revoke_and_restore"
    with sp.Popen(["timeout", "58s", os.environ["DROP_TEST"], case, "--exact", "--nocapture"],
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:
        grant_control(viewer.wait_for)
        for _ in ("file", "keyboard"):
            dismiss_copy_error(client, viewer.wait_for)
        output, _ = client.communicate()
        assert client.returncode == 0 and "1 passed" in output, "Permission test failed"
    assert "rustdesk-drop-" not in Path("/proc/self/mountinfo").read_text()
    print("Verified file and keyboard permissions in a live Wayland session")


def motion_drop(client, start, end):
    trace = ROOT / "files"
    before = trace.stat().st_size
    client.stdin.write(" ".join(map(str, (*start, *end))) + "\n")
    client.stdin.flush()
    result = next((line.partition("Motion reply ")[2].strip()
                   for line in client.stdout if "Motion reply " in line), None)
    assert result, "No result from the authenticated motion probe"
    name, status = result.split(" ", 1)
    assert re.fullmatch(r"z-motion-\d+\.txt", name)
    events = trace.read_bytes()[before:]
    from wayland_gesture import coordinates
    coords = coordinates(events)
    dest = ROOT / "destination"
    files = list(dest.rglob(name))
    print("Pointer trial", start, end, "reply", status, "targets",
          [str(f.relative_to(dest)) for f in files], "drag motion", coords[-5:])
    if status != "done":
        assert status.startswith("error ") and not files
        return None, coords
    assert len(files) == 1 and files[0].read_bytes() == name.encode()
    return files[0].parent, coords


def folder_center():
    for c in controls("nautilus"):
        if c.get_name() != "Alternate" or not c.get_state_set().contains(Atspi.StateType.SHOWING):
            continue
        box = c.get_extents(Atspi.CoordType.WINDOW)
        if box and box.width > 0 and box.height > 0:
            return box.x + box.width // 2, box.y + box.height // 2


def motion_trial(viewer, dest):
    case = "server::connection::wayland_permissions::pointer_motion"
    alternate = dest / "Alternate"
    alternate.mkdir()
    background = (530, 405)
    with sp.Popen(["timeout", "58s", os.environ["DROP_TEST"], case, "--exact", "--nocapture"],
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:
        grant_control(viewer.wait_for)
        actual, coords = motion_drop(client, background, background)
        assert actual == dest and coords, "Background control failed"
        center = viewer.wait_for("alternate folder icon", folder_center, 8)
        icon = tuple(c + p - q for c, p, q in zip(center, background, coords[-1]))
        print("Calibrated Nautilus folder", center, icon)
        actual, _ = motion_drop(client, icon, icon)
        assert actual == alternate, "Folder icon control failed"
        results = {"correct": 0, "cancelled": 0, "misdirected": 0}
        for _ in range(5):
            for start, end, expected in [(icon, background, alternate), (background, icon, dest)]:
                actual, _ = motion_drop(client, start, end)
                key = "cancelled" if actual is None else "correct" if actual == expected else "misdirected"
                results[key] += 1
        output, _ = client.communicate()
        assert client.returncode == 0 and "1 passed" in output
    print("Wayland motion outcomes", results)
    assert results["misdirected"] == 0, "File delivered to a different folder"


def session(dest):
    import x11_session as viewer
    from x11 import command
    launch("wm", "openbox", env=os.environ)
    via_viewer = os.environ["SCENARIO"] in ("viewer", "gesture", "preview")
    password = secrets.token_hex(12) if via_viewer else None
    viewer.configure(password)
    os.environ["WAYLAND_DEBUG"] = "client"
    app = viewer.start()
    viewer.wait_for("portable direct service", lambda: ":21118" in command("ss", "-ltn"))
    assert app.poll() is None
    if os.environ["SCENARIO"] == "input":
        from wayland_input import measure
        return measure(viewer, grant_control)
    if os.environ["SCENARIO"] == "motion":
        return motion_trial(viewer, dest)
    if os.environ["SCENARIO"] == "permissions":
        return permissions(viewer)
    assert via_viewer
    source = ROOT / "source"
    expected = offer(source)
    client = connect(viewer, password)
    grant_control(viewer.wait_for)
    viewer.wait_for("login", lambda: "handle_peer_info :" in viewer.logs())
    assert all(marker in viewer.logs() for marker in ("has_file_drop", "is_wayland"))
    viewer.wait_for("video", lambda: "Received first video frame" in viewer.logs())
    assert client.poll() is None and app.poll() is None
    print("Verified login, Wayland drop capability and first frame")
    point = drop_point(viewer, command)
    if os.environ["SCENARIO"] in ("gesture", "preview"):
        from wayland_gesture import exercise
        return exercise(point, dest, folder_center)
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
            ("files", ["wl_data_device", "wl_pointer", ".motion(", ".drop()", "text/uri-list",
                       ".get_toplevel(", ".set_parent(", ".set_modal(", ".set_title("]),
            ("methods", ["NotifyPointerMotionAbsolute", "NotifyPointerButton",
                         "org.gnome.Mutter.RemoteDesktop.Session"]),
        ]:
            if (ROOT / name).exists():
                log = (ROOT / name).read_text(errors="replace")
                print(name, {m: log.count(m) for m in markers})
                for trace in log.split("Unhandled Exception:")[1:]:
                    frames = re.findall(r"/([a-zA-Z_]+\.dart:\d+)", trace[:1500])
                    print("Exception frames", frames[:7])
        raise
