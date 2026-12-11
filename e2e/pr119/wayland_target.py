"""Observe keyboard text and pointer motion in the guest's real Wayland window."""

import argparse
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


def write_result(path, value):
    pending = path.with_suffix(".pending")
    pending.write_text(f"{value}\n")
    pending.replace(path)


def observe(position):
    window = Gtk.Window(title="PR 119 Wayland input target")
    keyboard = Gtk.Entry()
    window.add(keyboard)
    window.connect("destroy", Gtk.main_quit)
    keyboard.connect(
        "changed",
        lambda entry: write_result(position.with_name("keyboard"), entry.get_text()),
    )

    def report_focus(*_args):
        focused = window.is_active() and keyboard.has_focus()
        write_result(position.with_name("keyboard-focused"), "yes" if focused else "no")

    def show_requested_window():
        if not position.with_name("show-target").is_file():
            return True
        window.fullscreen()
        window.show_all()
        window.present()
        keyboard.grab_focus()
        report_focus()
        return False

    def report_pointer(_controller, x, y):
        write_result(position, f"{int(x)},{int(y)}")

    window.connect("notify::is-active", report_focus)
    keyboard.connect("notify::has-focus", report_focus)
    motion = Gtk.EventControllerMotion.new(window)
    motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    motion.connect("enter", report_pointer)
    motion.connect("motion", report_pointer)
    window.connect("map", lambda _window: write_result(position.with_name("target-visible"), "yes"))
    # Keep the desktop unobstructed while the portal asks the local user to share it.
    write_result(position, "ready")
    GLib.timeout_add(100, show_requested_window)
    Gtk.main()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-only", type=Path, required=True)
    observe(parser.parse_args().target_only)
