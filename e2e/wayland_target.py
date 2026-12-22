"""Measure absolute drags in the disposable GNOME guest for discussion 15843."""

from contextlib import closing
import hashlib
from pathlib import Path
import select
import subprocess
import sys
import time

CORE = Path("/usr/share/rustdesk/lib/librustdesk.so")
MICROS = 1_000_000
IDLE = 0.02


def check_service(directory):
    pid = subprocess.check_output(
        ["systemctl", "show", "rustdesk", "-p", "MainPID", "--value"], text=True
    ).strip()
    subprocess.run(["sudo", "grep", "-Fq", str(CORE), f"/proc/{int(pid)}/maps"], check=True)
    (directory / "loaded.sha256").write_text(hashlib.sha256(CORE.read_bytes()).hexdigest())


def run_target(position):
    import gi

    gi.require_versions({"Gtk": "3.0", "Gdk": "3.0"})
    from gi.repository import Gdk, GLib, Gtk

    window = Gtk.Window(title="Absolute mouse target")
    window.set_decorated(False)
    window.set_default_size(1280, 800)
    window.add(Gtk.Label(label="Drag and click target"))
    window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                      | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.ENTER_NOTIFY_MASK
                      | Gdk.EventMask.LEAVE_NOTIFY_MASK)
    buttons = position.with_name("app-order.txt")
    buttons.write_text("")

    def record(_widget, event):
        kinds = {Gdk.EventType.BUTTON_PRESS: "down", Gdk.EventType.BUTTON_RELEASE: "up"}
        if event.button == Gdk.BUTTON_PRIMARY and event.type in kinds:
            with buttons.open("a") as out:
                out.write(f"{kinds[event.type]} {event.time} {round(event.y)} {round(event.x)}\n")
        return True

    def status(_widget, event):
        print(f"TARGET event={event.type.value_nick} active={window.is_active()} "
              f"width={window.get_allocated_width()} height={window.get_allocated_height()}",
              flush=True)
        return False

    def start_after_login():
        if not position.with_name("observe-mouse").exists():
            return GLib.SOURCE_CONTINUE
        window.fullscreen()
        window.show_all()
        window.present()
        GLib.timeout_add(1500, ready)
        return GLib.SOURCE_REMOVE

    def ready():
        position.with_name("target-ready").write_text(
            f"active={window.is_active()} size={window.get_allocated_width()}x{window.get_allocated_height()}"
        )
        return GLib.SOURCE_REMOVE

    for signal in ["enter-notify-event", "leave-notify-event", "window-state-event"]:
        window.connect(signal, status)
    window.connect("button-press-event", record)
    window.connect("button-release-event", record)
    window.connect("destroy", Gtk.main_quit)
    GLib.timeout_add(100, start_after_login)
    position.write_text(window.get_display().__gtype__.name)
    Gtk.main()


def observe_mouse(directory):
    import evdev
    from wheel_probe import MOUSE_NAME, POLL_SECONDS, READY_SECONDS, wait_for_device

    deadline = time.monotonic() + READY_SECONDS
    while not (directory / "observe-mouse").exists():
        if time.monotonic() > deadline:
            raise TimeoutError("No request for evdev observation")
        time.sleep(POLL_SECONDS)
    check_service(directory)
    with closing(wait_for_device(evdev, MOUSE_NAME)) as mouse:
        with open("/tmp/rd-mouse-15843.txt", "w") as details:
            monitor = subprocess.Popen(
                ["sudo", "stdbuf", "-oL", "libinput", "debug-events", "--device", mouse.path],
                stdout=details, stderr=subprocess.STDOUT
            )
        time.sleep(0.2)
        if monitor.poll() is not None:
            raise RuntimeError("libinput could not open the guest's RustDesk mouse")
        with (directory / "mouse-order.txt").open("w") as output:
            read_mouse(mouse, evdev.ecodes, output)


def read_mouse(mouse, codes, output):
    x = y = -1
    while True:
        if not select.select([mouse.fd], [], [], IDLE)[0]:
            output.flush()
            continue
        for event in mouse.read():
            if event.type == codes.EV_SYN and event.code == codes.SYN_DROPPED:
                raise RuntimeError("Kernel observer lost events")
            if event.type == codes.EV_ABS and event.code == codes.ABS_Y:
                y = event.value
                continue
            if event.type == codes.EV_ABS and event.code == codes.ABS_X:
                x = event.value
                kind = "move"
            elif event.type == codes.EV_KEY and event.code == codes.BTN_LEFT:
                kind = "down" if event.value else "up"
            else:
                continue
            micros = event.sec * MICROS + event.usec
            output.write(f"{kind} {micros} {y} {x}\n")
            if kind != "move":
                output.flush()


if __name__ == "__main__":
    action, path = sys.argv[1:]
    if action == "--target-only":
        run_target(Path(path))
    elif action == "observe-mouse":
        observe_mouse(Path(path))
    else:
        raise ValueError("Unknown observation mode")
