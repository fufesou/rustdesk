"""Measure viewer and Nautilus behavior in isolated RustDesk X11 sessions."""

import errno
import os
from pathlib import Path
import signal
import subprocess as sp
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi
from x11 import command, show
from x11_session import (
    APP, DEST, HEIGHT, HOME, WIDTH, controller, controller_drag, login, mounts, reject_drop,
    rejection_visible, wait_for,
)

MAX_FILES = 16_384 - 1  # One entry is taken by the directory.
PROMPT_SECONDS = 33
COPY_IDLE_SECONDS = 5 * 60
PROMPT_MARGIN = 10
MIN_BUTTON_PIXELS = 25
OLD = b"original target"
NEW = b"different source bytes"


def process(viewer):
    pid = controller("xdotool", "getwindowpid", viewer.window)
    assert pid.isdecimal()
    proc = Path("/proc") / pid
    assert (proc / "exe").samefile(APP)
    return proc


def capacity(viewer):
    proc = process(viewer)
    limits = (proc / "limits").read_text().splitlines()
    soft, hard = next(line.split()[3:5] for line in limits if line.startswith("Max open files"))
    opened = len(list((proc / "fd").iterdir()))
    count = min(int(soft), MAX_FILES)
    print("Live Linux viewer RLIMIT_NOFILE", soft, hard, "open", opened, "folder files", count)
    folder = HOME / "large"
    folder.mkdir()
    for index in range(count):
        (folder / str(index)).touch()
    # The rejecting native window can only see the offer after the viewer has opened every file.
    reject_drop([folder], viewer)
    print("Verified Linux viewer prepared and delivered the offer for", count, "files")


def prompt_button(name="Replace"):
    def find(node):
        if node.get_role() == Atspi.Role.PUSH_BUTTON and node.get_name() == name:
            if node.get_state_set().contains(Atspi.StateType.SHOWING):
                return node
        for i in range(node.get_child_count()):
            child = node.get_child_at_index(i)
            result = find(child) if child else None
            if result:
                return result

    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app and "nautilus" in (app.get_name() or "").lower():
            result = find(app)
            if result:
                return result


def conflict(viewer):
    source = HOME / "conflict.txt"
    target = DEST / source.name
    source.write_bytes(NEW)
    target.write_bytes(OLD)
    controller_drag([source], viewer)
    wait_for("Nautilus Replace prompt", prompt_button, 12)
    assert len(mounts()) == 1 and target.read_bytes() == OLD
    print("Verified Replace prompt on a live mount")
    return source, target


def overwrite(viewer, seconds):
    source, target = conflict(viewer)
    start = time.monotonic()
    while time.monotonic() - start < seconds and mounts():
        time.sleep(0.1)
    elapsed = round(time.monotonic() - start, 1)
    print("Nautilus waiting", elapsed, "seconds, mounted", bool(mounts()))
    remaining = seconds - (time.monotonic() - start)
    if remaining > 0:
        time.sleep(remaining)
    button = prompt_button()
    assert button and target.read_bytes() == OLD and button.do_action(0)
    print("Clicked Replace after", seconds, "seconds")

    def delivered():
        return target.is_file() and target.read_bytes() == NEW and not mounts()

    wait_for("new bytes or viewer rejection", lambda: delivered() or rejection_visible(viewer))
    if not delivered():
        # Let Nautilus process the confirmation before inspecting the final target.
        wait_for("Nautilus closed Replace", lambda: not prompt_button(), 10)
        wait_for("Nautilus handled the conflict", lambda: delivered() or prompt_button("Cancel"), 10)
    assert source.read_bytes() == NEW
    print("Overwrite result: copied", delivered(), "old bytes preserved",
          target.is_file() and target.read_bytes() == OLD, "viewer error", rejection_visible(viewer))
    assert delivered(), "Confirmed overwrite failed"


def expiry(viewer):
    source, target = conflict(viewer)
    start = time.monotonic()
    wait_for("unmount during an unanswered prompt", lambda: not mounts(),
             COPY_IDLE_SECONDS + PROMPT_MARGIN)
    elapsed = time.monotonic() - start
    assert abs(elapsed - COPY_IDLE_SECONDS) < PROMPT_MARGIN, elapsed
    wait_for("viewer timeout error", lambda: rejection_visible(viewer), PROMPT_MARGIN)
    assert source.read_bytes() == NEW and target.read_bytes() == OLD
    print("Verified idle unmount and intact files after", round(elapsed, 1), "seconds")


def click_busy_button(viewer, action):
    from gi.repository import Gdk

    # MyTheme.grayBg and accent. Both actions must be visible on the same row.
    colors = {"Continue": bytes.fromhex("efeff2"), "Stop": bytes.fromhex("0071ff")}
    left, top = viewer.point[0], viewer.point[1] - HEIGHT // 20
    image = Gdk.pixbuf_get_from_window(viewer.screen.get_root_window(), left, top, WIDTH // 2, HEIGHT // 5)
    pixels, stride = image.get_pixels(), image.get_rowstride()
    channels = image.get_n_channels()
    assert channels == len(colors[action])
    rows = [pixels[i:i + stride] for i in range(0, len(pixels), stride)]
    buttons = [(y, row) for y, row in enumerate(rows)
               if all(row.count(rgb) >= MIN_BUTTON_PIXELS for rgb in colors.values())]
    assert buttons, {name: max(row.count(rgb) for row in rows) for name, rgb in colors.items()}
    y, row = buttons[len(buttons) // 2]
    rgb = colors[action]
    x = (row.index(rgb) + row.rindex(rgb)) // (2 * channels)
    print("Clicking", action, "at", x, y, "within the dialog area")
    controller("xdotool", "mousemove", str(left + x), str(top + y), "click", "1")


def dismiss(viewer):
    source, target = conflict(viewer)
    dialog = int(command("xdotool", "getactivewindow"))
    button = prompt_button("Cancel")
    assert button and button.do_action(0)
    start = time.monotonic()
    # Traversing the AT-SPI tree while the dialog closes can crash Nautilus 46.4.
    wait_for("cancelled Nautilus prompt", lambda: dialog not in {
        int(line.split()[0], 16) for line in command("wmctrl", "-l").splitlines()}, 5)
    assert command("xdotool", "search", "--onlyvisible", "--name", DEST.name)
    print("Nautilus cancelled the copy, mounted", bool(mounts()), "viewer error", rejection_visible(viewer))
    retry = HOME / "after-cancel.txt"
    retry.write_bytes(NEW)
    received = DEST / retry.name
    for action in ("Continue", "Stop"):
        controller_drag([retry], viewer)
        wait_for("busy drop dialog", lambda: rejection_visible(viewer), 10)
        assert len(mounts()) == 1 and not received.exists()
        click_busy_button(viewer, action)
        wait_for("closed busy dialog", lambda: not rejection_visible(viewer), 5)
        if action == "Continue":
            assert len(mounts()) == 1, "Closing the dialog cancelled the first drop"
            print("Verified closing the dialog left the original drop active")
    wait_for("unmount after Stop", lambda: not mounts(), 3)
    assert not received.exists(), "A new copy used stale coordinates"
    print("Verified explicit cancellation after", round(time.monotonic() - start, 1), "seconds")
    controller_drag([retry], viewer)
    wait_for("post-cancel retry", lambda: received.is_file() and not mounts(), 10)
    assert source.read_bytes() == NEW and target.read_bytes() == OLD
    assert received.read_bytes() == retry.read_bytes() == NEW
    print("Verified the next drag delivered the new bytes after Stop")


def stalled_receiver(x, y):
    from gi.repository import Gdk, Gtk

    offered = []

    def on_motion(widget, context, x, y, timestamp):
        offered.append(any(t.name() == "text/uri-list" for t in context.list_targets()))
        # Leave XdndPosition unanswered until the RustDesk client has cancelled.
        return True

    cover = Gtk.Window()
    cover.set_decorated(False)
    cover.set_keep_above(True)
    cover.set_default_size(200, 160)
    cover.move(x - 100, y - 80)
    cover.drag_dest_set(Gtk.DestDefaults(0), [Gtk.TargetEntry.new("text/uri-list", 0, 0)],
                        Gdk.DragAction.COPY)
    cover.connect("drag-motion", on_motion)
    cover.show_all()
    wait_for("visible Xdnd receiver", cover.get_mapped)
    return cover, offered


def idle_retry():
    DEST.mkdir()
    _, x, y = show(DEST, "nautilus")
    (DEST / "conflict.txt").write_bytes(OLD)
    (HOME / "conflict.txt").write_bytes(NEW)
    (HOME / "retry.txt").write_bytes(b"independent retry")
    stalled = os.environ["SCENARIO"] == "stalled"
    if stalled:
        cover, offered = stalled_receiver(x, y)
    case = "server::connection::idle_review::cancel_waiting_drop"
    with sp.Popen(["timeout", "58s", os.environ["DROP_TEST"], case, "--exact", "--nocapture"],
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:
        client.stdin.write(f"{x} {y}\n")
        client.stdin.flush()
        if stalled:
            wait_for("unacknowledged Xdnd motion", lambda: any(offered), 6)
            assert cover.get_mapped()
            print("Cancelling while XdndPosition is unanswered")
        else:
            wait_for("Nautilus Replace prompt", prompt_button, 12)
            print("Cancelling while the real Replace prompt is open")
        assert len(mounts()) == 1 and (DEST / "conflict.txt").read_bytes() == OLD
        output, _ = client.communicate("cancel\n")
        assert not mounts() and (DEST / "conflict.txt").read_bytes() == OLD
        assert client.returncode == 0 and "1 passed" in output, "Idle cancellation failed"


def disconnect(viewer):
    source, target = conflict(viewer)
    cm = Path("/proc") / command("pgrep", "-f", r"/rustdesk --cm$")
    assert (cm / "exe").samefile(APP)
    proc = process(viewer)
    assert proc != cm and b"--connect" in (proc / "cmdline").read_bytes()
    assert "ESTAB" in command("ss", "-tn", "sport", "=", ":21118")
    start = time.monotonic()
    os.kill(int(proc.name), signal.SIGTERM)
    wait_for("viewer disconnect", lambda: "ESTAB" not in command("ss", "-tn", "sport", "=", ":21118"), 5)
    print("Verified TCP disconnect during the prompt")
    while mounts() and cm.exists() and time.monotonic() - start < 35:
        time.sleep(0.1)
    print("After disconnect", round(time.monotonic() - start, 1), "seconds, CM alive",
          cm.exists(), "mounted", bool(mounts()))
    assert target.read_bytes() == OLD and source.read_bytes() == NEW
    if mounts():
        mount, = mounts()
        for sample in (0, 8):
            if sample:
                time.sleep(sample)
            print("Mount recheck after CM exit", sample, "seconds, mounted", mount in mounts())
            assert mount in mounts(), "Mount went away after the CM process exited"
            try:
                (mount / source.name).stat()
            except OSError as error:
                print("Remaining mount stat errno", error.errno)
                assert error.errno == errno.ENOTCONN
            else:
                raise AssertionError("Detached mount still serving data")
        raise AssertionError("Drop mount outlived its connection manager")
    assert time.monotonic() - start < 6, "Cancelled drop lasted past the CM idle grace period"


def empty_folders(viewer):
    root = HOME / "only-folders"
    case = os.environ["SCENARIO"]
    count = 8 if case == "empty" else 1
    names = [Path(f"folder-{i}") for i in range(count)]
    if case != "single":
        names = [p / "child" / "empty" for p in names]
    for name in names:
        (root / name).mkdir(parents=True)
    expected = {p.relative_to(root) for p in root.rglob("*")}
    controller_drag(sorted(root.iterdir()), viewer)

    def directories():
        return {p.relative_to(DEST) for p in DEST.rglob("*") if p.is_dir()}

    try:
        wait_for("all empty subdirectories", lambda: directories() == expected and not mounts(), 15)
    finally:
        print("Empty tree directories", len(directories()), "expected", len(expected),
              "viewer error", rejection_visible(viewer), "mounted", bool(mounts()),
              "Nautilus cancel prompt", bool(prompt_button("Cancel")))
        assert {p.relative_to(root) for p in root.rglob("*")} == expected
    assert not any(p.is_file() for p in DEST.rglob("*"))


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true" and HOME.is_relative_to(os.environ["RUNNER_TEMP"])
    assert os.environ["DISPLAY"] == ":99" and not mounts()
    tests = {"limits": capacity, "empty": empty_folders, "disconnect": disconnect,
             "single": empty_folders, "nested": empty_folders, "dismiss": dismiss, "expiry": expiry,
             "replace": lambda v: overwrite(v, 0), "delayed": lambda v: overwrite(v, PROMPT_SECONDS)}
    if os.environ["SCENARIO"] in ("idle", "stalled"):
        idle_retry()
    else:
        tests[os.environ["SCENARIO"]](login())
    assert not mounts()
