"""Click the real GNOME consent dialog and observe its scroll calls."""

import json
from pathlib import Path
import subprocess
import sys
import time

REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
PORTAL = "org.freedesktop.portal.Desktop"
WAIT_SECONDS = 75
POLL_SECONDS = 0.05


def descendants(node):
    if node is not None:
        yield node
        for index in range(node.get_child_count()):
            yield from descendants(node.get_child_at_index(index))


def actions(node):
    return {node.get_action_name(index): index for index in range(node.get_n_actions())}


def approve(ready):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    deadline = time.monotonic() + WAIT_SECONDS
    reported = False
    while time.monotonic() < deadline:
        dialogs = (
            item for item in descendants(Atspi.get_desktop(0))
            if item.get_role() in (Atspi.Role.FRAME, Atspi.Role.DIALOG)
            and item.get_name() == "Remote Desktop"
        )
        for dialog in dialogs:
            if not reported:
                controls = [
                    (node.get_role_name(), node.get_name(), list(commands))
                    for node in descendants(dialog)
                    if (commands := actions(node)).keys() & {"click", "toggle"}
                ]
                print(f"GNOME Remote Desktop controls: {controls}", flush=True)
                reported = True
            if approve_dialog(Atspi, dialog):
                message = "Approved the Remote Desktop Share dialog with input enabled"
                ready.write_text(message + "\n")
                print(message, flush=True)
                return
        time.sleep(POLL_SECONDS)
    raise TimeoutError("GNOME did not present an enabled Remote Desktop Share button")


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
    displays = [
        item
        for node in nodes
        if node.get_name().lstrip("_") == "Display"
        for item in descendants(node)
        if item.get_role() in (atspi.Role.TOGGLE_BUTTON, atspi.Role.RADIO_BUTTON)
        and "click" in actions(item)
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
