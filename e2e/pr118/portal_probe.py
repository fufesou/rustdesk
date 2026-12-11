"""Click the real GNOME consent dialog and observe its scroll calls."""

import json
from pathlib import Path
import subprocess
import sys
import time

REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
PORTAL = "org.freedesktop.portal.Desktop"
WAIT_SECONDS = 75
POLL_SECONDS = 0.4


def children(node):
    if node is not None:
        for index in range(node.get_child_count()):
            child = node.get_child_at_index(index)
            if child is not None:
                yield child


def descendants(node):
    yield node
    for child in children(node):
        yield from descendants(child)


def actions(node):
    return {node.get_action_name(index): index for index in range(node.get_n_actions())}


def approve(ready):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    deadline = time.monotonic() + WAIT_SECONDS
    reported = False
    reported_removed = False
    while time.monotonic() < deadline:
        try:
            for dialog in remote_dialogs(Atspi):
                if not reported:
                    print("GNOME Remote Desktop dialog is visible", flush=True)
                    reported = True
                if approve_dialog(Atspi, dialog):
                    message = "Approved the Remote Desktop Share dialog with input enabled"
                    ready.write_text(message + "\n")
                    print(message, flush=True)
                    return
        except GLib.Error as error:
            if "/org/a11y/atspi/accessible/" not in error.message or "does not exist" not in error.message:
                raise
            if not reported_removed:
                print(f"An AT-SPI object was removed during consent discovery: {error.message.strip()}", flush=True)
                reported_removed = True
        time.sleep(POLL_SECONDS)
    raise TimeoutError("GNOME did not present an enabled Remote Desktop Share button")


def remote_dialogs(atspi):
    for application in children(atspi.get_desktop(0)):
        for window in children(application):
            if window.get_role() in (atspi.Role.FRAME, atspi.Role.DIALOG) and window.get_name() == "Remote Desktop":
                yield window


def approve_dialog(atspi, dialog):
    nodes = list(descendants(dialog))
    for node in nodes:
        if node.get_name().replace("_", "").casefold() == "allow remote interaction":
            toggle = actions(node).get("toggle")
            if toggle is None:
                continue
            if not node.get_state_set().contains(atspi.StateType.CHECKED):
                node.do_action(toggle)
                return False
            for button in nodes:
                if button.get_role() == atspi.Role.PUSH_BUTTON and button.get_name() == "Share":
                    if button.get_state_set().contains(atspi.StateType.SENSITIVE):
                        click = actions(button).get("click")
                        return click is not None and button.do_action(click)
                    select_virtual_display(atspi, nodes)
                    return False
    return False


def select_virtual_display(atspi, nodes):
    # The fixture exposes one monitor and GNOME's display group label changes across GTK versions.
    displays = [
        node for node in nodes
        if node.get_role() in (atspi.Role.TOGGLE_BUTTON, atspi.Role.RADIO_BUTTON)
        and node.get_state_set().contains(atspi.StateType.SENSITIVE)
        and "click" in actions(node)
    ]
    if len(displays) == 1 and not displays[0].get_state_set().contains(atspi.StateType.CHECKED):
        displays[0].do_action(actions(displays[0])["click"])


def observe(log):
    match = f"type='method_call',destination='{PORTAL}',interface='{REMOTE_DESKTOP}'"
    with subprocess.Popen(
        ["busctl", "--user", "--json=short", f"--match={match}", "monitor"],
        stdout=subprocess.PIPE, text=True,
    ) as monitor, log.open("w", buffering=1) as output:
        for line in monitor.stdout:
            message = json.loads(line)
            if message["member"] == "NotifyPointerAxisDiscrete":
                _, _, axis, steps = message["payload"]["data"]
                output.write(json.dumps({"axis": axis, "steps": steps}) + "\n")
            elif message["member"] == "NotifyPointerAxis":
                _, options, x, y = message["payload"]["data"]
                finish = options.get("finish", {}).get("data", False)
                output.write(json.dumps({"x": x, "y": y, "finish": finish}) + "\n")
        raise RuntimeError(f"Portal monitor exited with status {monitor.wait()}")


if __name__ == "__main__":
    operation, path = sys.argv[1:]
    {"approve": approve, "observe": observe}[operation](Path(path))
