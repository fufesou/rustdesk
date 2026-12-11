"""Observe keyboard text and pointer motion in the guest's real Wayland window."""

import argparse
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk


def write_result(path, value):
    pending = path.with_suffix(".pending")
    pending.write_text(f"{value}\n")
    pending.replace(path)


def observe(position):
    window = Gtk.Window(title="PR 119 Wayland input target")
    keyboard = Gtk.Entry()
    keyboard.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
    window.add(keyboard)
    window.connect("destroy", Gtk.main_quit)
    keyboard.connect(
        "changed",
        lambda entry: write_result(position.with_name("keyboard"), entry.get_text()),
    )

    def motion(_widget, event):
        write_result(position, f"{int(event.x)},{int(event.y)}")
        return False

    keyboard.connect("motion-notify-event", motion)
    window.fullscreen()
    window.show_all()
    keyboard.grab_focus()
    write_result(position, "ready")
    Gtk.main()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-only", type=Path, required=True)
    observe(parser.parse_args().target_only)
