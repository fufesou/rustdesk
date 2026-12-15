"""Record the X11 editor buffer and shortcut events in the IME fixture."""

import json
import os
import time

import gi

from ime import BUFFER, EDITOR, EVIDENCE, LEFT_ARROW_EVENTS, TAB_EVENTS
from word_edit import PERIOD_TARGET, START_TEXT, TAP_OFFSET, WORD_TARGET

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk


def record_command(_, event):
    name = Gdk.keyval_name(event.keyval)
    phase = "down" if event.type == Gdk.EventType.KEY_PRESS else "up"
    with (EVIDENCE / "command-events.jsonl").open("a") as events:
        print(json.dumps([name, phase, event.hardware_keycode]), file=events)
    # Handle navigation as editor shortcuts so each probe starts at the same caret.
    return name in {"Menu", "Pause", "Scroll_Lock", "Insert", "Delete", "Home", "End", "Page_Up",
                    "Page_Down", "Left", "Right", "Up", "Down", "Escape", "KP_Left", "KP_Right", "KP_Up", "KP_Down",
                    "KP_Home", "KP_End", "KP_Page_Up", "KP_Next", "KP_Insert", "KP_Delete"}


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


def locate_target(view, offset, target):
    rect = view.get_iter_location(view.get_buffer().get_iter_at_offset(offset))
    window_type = Gtk.TextWindowType.TEXT
    x, y = view.buffer_to_window_coords(window_type, rect.x, rect.y + rect.height // 2)
    _, left, top = view.get_window(window_type).get_origin()
    screen = view.get_screen()
    target.write_text(json.dumps([left + x, top + y, screen.get_width(), screen.get_height()]))


def record_canvas_tap(view, event):
    if event.button == Gdk.BUTTON_PRIMARY and PERIOD_TARGET.exists():
        TAP_OFFSET.write_text(str(view.get_buffer().props.cursor_position))
    return False


def save_buffer(buffer, view):
    content = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
    if content == START_TEXT:
        locate_target(view, START_TEXT.index("home"), WORD_TARGET)
        locate_target(view, START_TEXT.index("."), PERIOD_TARGET)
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
    buffer.connect("changed", save_buffer, view)
    view.connect("button-release-event", record_canvas_tap)
    for signal in ("key-press-event", "key-release-event"):
        if os.environ.get("PR17002_COMMANDS"):
            view.connect(signal, record_command)
        view.connect(signal, record_tab_chord)
        view.connect(signal, record_left_arrow)
    save_buffer(buffer, view)
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    view.grab_focus()
    Gtk.main()


if __name__ == "__main__":
    editor()
