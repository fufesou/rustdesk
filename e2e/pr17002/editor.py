"""Record the X11 editor buffer and shortcut events in the IME fixture."""

import json
import time

import gi

from ime import BUFFER, EDITOR, EVIDENCE, LEFT_ARROW_EVENTS, TAB_EVENTS

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk


def record_tab_chord(_, event):
    if event.keyval not in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Shift_L):
        return False
    phase = "down" if event.type == Gdk.EventType.KEY_PRESS else "up"
    with TAB_EVENTS.open("a") as events:
        print(Gdk.keyval_name(event.keyval), phase, bool(event.state & Gdk.ModifierType.SHIFT_MASK), file=events)
    return event.keyval != Gdk.KEY_Shift_L  # Keep focus until Tab is released.


def record_left_arrow(_, event):
    if event.keyval == Gdk.KEY_Left:
        phase = "down" if event.type == Gdk.EventType.KEY_PRESS else "up"
        with LEFT_ARROW_EVENTS.open("a") as events:
            print(phase, file=events)
    return False


def save_buffer(buffer):
    content = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
    change = {"monotonic_ns": time.monotonic_ns(), "text": content}
    with (EVIDENCE / "x11-buffer-changes.jsonl").open("a") as history:
        print(json.dumps(change, ensure_ascii=False), file=history)
    current = BUFFER.with_suffix(".tmp")
    current.write_text(content)
    current.replace(BUFFER)


def editor():
    window = Gtk.Window(title=EDITOR)
    window.set_default_size(720, 420)
    view = Gtk.TextView()
    window.add(view)
    buffer = view.get_buffer()
    buffer.connect("changed", save_buffer)
    for signal in ("key-press-event", "key-release-event"):
        view.connect(signal, record_tab_chord)
        view.connect(signal, record_left_arrow)
    save_buffer(buffer)
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    view.grab_focus()
    Gtk.main()


if __name__ == "__main__":
    editor()
