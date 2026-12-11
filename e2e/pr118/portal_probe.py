"""Approve native portal dialogs and observe their scroll calls."""

import json
from pathlib import Path
import socket
import subprocess
import sys
import time

REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
PORTAL = "org.freedesktop.portal.Desktop"
WAIT_SECONDS = 75
POLL_SECONDS = 0.4
QMP_TIMEOUT = 5
QMP_COORDINATE_LIMIT = 0x7FFF
COSMIC_RENDER_SECONDS = 2
COSMIC_SELECT_SECONDS = 0.5
# Monitor preview and Allow button on the fixture's single 3840 × 2160 output.
COSMIC_CONSENT_POINTS = ((0.5, 0.563), (0.618, 0.757))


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


def approve(ready, screen_cast=False):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    deadline = time.monotonic() + WAIT_SECONDS
    title = "Share Screen" if screen_cast else "Remote Desktop"
    reported = False
    reported_removed = False
    while time.monotonic() < deadline:
        try:
            for dialog in dialogs(Atspi, title):
                if not reported:
                    print(f"GNOME {title} dialog is visible", flush=True)
                    reported = True
                approved = (
                    click_share(Atspi, list(descendants(dialog)))
                    if screen_cast
                    else approve_dialog(Atspi, dialog)
                )
                if approved:
                    message = f"Approved the GNOME {title} dialog"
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
    raise TimeoutError(f"GNOME did not present an enabled Share button in {title}")


def dialogs(atspi, title):
    for application in children(atspi.get_desktop(0)):
        for window in children(application):
            if window.get_role() in (atspi.Role.FRAME, atspi.Role.DIALOG) and window.get_name() == title:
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
            return click_share(atspi, nodes)
    return False


def click_share(atspi, nodes):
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
        ["stdbuf", "-oL", "busctl", "--user", "--json=short", f"--match={match}", "monitor"],
        stdout=subprocess.PIPE, text=True,
    ) as monitor, log.open("w", buffering=1) as output:
        for line in monitor.stdout:
            message = json.loads(line)
            if message["member"] == "Start":
                log.with_name("portal-started").touch()
            elif message["member"] == "NotifyPointerAxisDiscrete":
                _, _, axis, steps = message["payload"]["data"]
                output.write(json.dumps({"axis": axis, "steps": steps}) + "\n")
            elif message["member"] == "NotifyPointerAxis":
                _, options, x, y = message["payload"]["data"]
                finish = options.get("finish", {}).get("data", False)
                output.write(json.dumps({"x": x, "y": y, "finish": finish}) + "\n")
        raise RuntimeError(f"Portal monitor exited with status {monitor.wait()}")


def qmp(channel, command, **arguments):
    channel.write(json.dumps({"execute": command, "arguments": arguments}).encode() + b"\n")
    while True:
        reply = json.loads(channel.readline())
        if "error" in reply:
            raise RuntimeError(reply["error"])
        if "return" in reply:
            return


def click_guest(channel, point):
    motion = [
        {"type": "abs", "data": {"axis": axis, "value": round(value * QMP_COORDINATE_LIMIT)}}
        for axis, value in zip(("x", "y"), point)
    ]
    press = {"type": "btn", "data": {"button": "left", "down": True}}
    release = {"type": "btn", "data": {"button": "left", "down": False}}
    qmp(channel, "input-send-event", events=[*motion, press])
    qmp(channel, "input-send-event", events=[release])


def approve_cosmic(guest):
    started = guest / "share" / "portal-started"
    deadline = time.monotonic() + WAIT_SECONDS
    while not started.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("COSMIC did not receive a Remote Desktop Start request")
        time.sleep(POLL_SECONDS)
    time.sleep(COSMIC_RENDER_SECONDS)
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(QMP_TIMEOUT)
        connection.connect(str(guest / "monitor.sock"))
        with connection.makefile("rwb", buffering=0) as channel:
            greeting = json.loads(channel.readline())
            if "QMP" not in greeting:
                raise RuntimeError("The guest monitor did not send a QMP greeting")
            qmp(channel, "qmp_capabilities")
            click_guest(channel, COSMIC_CONSENT_POINTS[0])
            time.sleep(COSMIC_SELECT_SECONDS)
            click_guest(channel, COSMIC_CONSENT_POINTS[1])
    print("Selected the virtual monitor and clicked Allow in the COSMIC guest", flush=True)


if __name__ == "__main__":
    operation, path = sys.argv[1:]
    if operation == "approve-screen":
        approve(Path(path), screen_cast=True)
    else:
        {"approve": approve, "approve-cosmic": approve_cosmic, "observe": observe}[operation](Path(path))
