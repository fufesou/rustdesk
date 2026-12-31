import ctypes as c
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time

xlib = c.CDLL("libX11.so.6")
xlib.XOpenDisplay.restype = c.c_void_p
dpy = c.c_void_p(xlib.XOpenDisplay(None))
if not dpy:
    sys.exit("No X11 display")
xlib.XInternAtom.restype = c.c_ulong
xlib.XGetSelectionOwner.restype = c.c_ulong
clipboard = xlib.XInternAtom(dpy, b"CLIPBOARD", False)
owner = xlib.XGetSelectionOwner(dpy, clipboard)

class Event(c.Structure):
    _fields_ = [("type", c.c_int), ("serial", c.c_ulong), ("send", c.c_int),
                ("display", c.c_void_p), ("window", c.c_ulong), ("message", c.c_ulong),
                ("format", c.c_int), ("data", c.c_long * 5), ("pad", c.c_long * 24)]

def command(*args):
    return sp.check_output(args, text=True, timeout=7).strip()

def close(win, name):
    if name not in command("xdotool", "getwindowname", win):
        return
    root = xlib.XDefaultRootWindow(dpy)
    close = xlib.XInternAtom(dpy, b"_NET_CLOSE_WINDOW", False)
    event = Event(33, 0, 1, dpy.value, int(win), close, 32)
    xlib.XSendEvent(dpy, root, False, (1 << 19) | (1 << 20), c.byref(event))
    xlib.XSync(dpy, False)

def wait_for_empty_folder(title):
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    def children(item):
        return (item.get_child_at_index(i) for i in range(item.get_child_count()))

    def ready(item):
        if item.get_role() == Atspi.Role.LABEL and item.get_name() == "Folder is Empty":
            return item.get_state_set().contains(Atspi.StateType.SHOWING)
        return any(ready(child) for child in children(item) if child)

    desktop = Atspi.get_desktop(0)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        for app in children(desktop):
            if app and "nautilus" in app.get_name().lower():
                for win in children(app):
                    if win and win.get_name() == title and ready(win):
                        return
        time.sleep(0.05)
    raise RuntimeError("Nautilus has not finished loading the empty test folder")

def show(path, manager):
    sp.Popen([manager, "--new-window", str(path)], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    windows = command("xdotool", "search", "--sync", "--onlyvisible", "--name", path.name)
    win = windows.splitlines()[-1]
    command("xdotool", "windowraise", win)
    command("xdotool", "windowfocus", "--sync", win)
    print(command("xprop", "-id", win, "XdndAware", "WM_CLASS"), file=sys.stderr)
    if manager == "nautilus":
        wait_for_empty_folder(path.name)
    bounds = dict(line.split("=") for line in command("xdotool", "getwindowgeometry", "--shell", win).splitlines())
    x = int(bounds["X"]) + int(bounds["WIDTH"]) * 3 // 4
    y = int(bounds["Y"]) + int(bounds["HEIGHT"]) * 2 // 3
    return win, x, y

def run():
    dest = Path(tempfile.mkdtemp(prefix="rd-x11-", dir=Path.cwd()))
    mode = sys.argv[2]
    win = None
    try:
        x, y = -30000, -30000
        if mode != "reject":
            win, x, y = show(dest, sys.argv[3])
        sp.run([sys.argv[1], str(x), str(y), str(dest), mode], check=True, timeout=50)
        if xlib.XGetSelectionOwner(dpy, clipboard) != owner:
            sys.exit("Clipboard owner changed")
        print("Clipboard owner unchanged", file=sys.stderr)
    finally:
        if win:
            close(win, dest.name)

if __name__ == "__main__":
    run()
