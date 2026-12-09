"""Publish independent MIME targets on the native X11 clipboard."""
import json
import sys

from Xlib import X, Xatom, display
from Xlib.protocol.event import SelectionNotify


def publish_formats(connection, formats):
    atoms = {connection.intern_atom(mime): data.encode() for mime, data in formats.items()}
    targets = connection.intern_atom("TARGETS")
    selection = connection.intern_atom("CLIPBOARD")
    owner = connection.screen().root.create_window(0, 0, 1, 1, 0, X.CopyFromParent)
    owner.set_selection_owner(selection, X.CurrentTime)
    connection.sync()
    if connection.get_selection_owner(selection) != owner:
        raise RuntimeError("X11 rejected the clipboard fixture owner")
    print("READY", flush=True)
    while True:
        request = connection.next_event()
        if request.type == X.SelectionClear:
            return
        if request.type == X.SelectionRequest:
            respond(request, targets, atoms)


def respond(request, targets, formats):
    prop = request.property or request.target
    if request.target == targets:
        request.requestor.change_property(prop, Xatom.ATOM, 32, [targets, *formats])
    elif request.target in formats:
        request.requestor.change_property(prop, request.target, 8, formats[request.target])
    else:
        prop = X.NONE
    request.requestor.send_event(SelectionNotify(time=request.time, requestor=request.requestor,
                                                 selection=request.selection, target=request.target,
                                                 property=prop))
    request.requestor.display.flush()


if __name__ == "__main__":
    connection = display.Display()
    try:
        publish_formats(connection, json.loads(sys.argv[1]))
    finally:
        connection.close()
