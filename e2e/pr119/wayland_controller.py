"""Send ordinary remote input to a throwaway guest after password authentication."""

import os
from pathlib import Path
import socket
import sys
import time

import controller
from controller import HOST, PORT, Session, proto
from portal_probe import click_guest
from wayland_consent import approve_screen_share, virtual_console

MARKER = "pr119wayland"
EVENT_TIMEOUT = 8
MOUSE_MOVE_RELATIVE = 5


class WaylandSession(Session):
    def __init__(self, sock, monitor):
        super().__init__(sock)
        self.monitor = monitor

    def receive(self, deadline):
        message = super().receive(deadline)
        if message.misc.HasField("close_reason"):
            raise RuntimeError("The host sent an explicit close before login completed")
        if message.HasField("message_box") and message.message_box.title == "Wayland":
            if self.monitor is None:
                raise RuntimeError("The host requested an unexpected Wayland screen-sharing prompt")
            print("The host requested selection of the shared Wayland screen", flush=True)
            approve_screen_share(self.monitor)
            self.monitor = None
        return message

    def wait_for(self, description, predicate):
        try:
            message = super().wait_for(description, predicate)
        except ConnectionError as error:
            detail = "socket closed by host" if type(error) is ConnectionError else type(error).__name__
            raise RuntimeError(f"Unable to receive {description}: {detail}") from None
        except OSError as error:
            raise RuntimeError(f"Unable to receive {description}: {type(error).__name__}") from None
        print(f"Received {description}", flush=True)
        return message


def send_mouse(session, mask, x=0, y=0):
    session.send(proto.Message(mouse_event=proto.MouseEvent(mask=mask, x=x, y=y)))


def wait_for_file(path, expected):
    deadline = time.monotonic() + EVENT_TIMEOUT
    while time.monotonic() < deadline:
        if path.is_file():
            value = path.read_text().strip()
            if expected(value):
                return value
        time.sleep(0.1)
    raise TimeoutError(f"The guest did not report the expected {path.name} event")


def verify_pointer(session, display, position):
    def horizontal(point):
        return int(point.split(",", 1)[0])

    start = horizontal(wait_for_file(position, lambda point: "," in point))
    direction = 1 if start < display.width // 2 else -1
    delta = direction * (display.width // 8)
    send_mouse(session, MOUSE_MOVE_RELATIVE, delta)
    first = horizontal(
        wait_for_file(position, lambda point: (horizontal(point) - start) * direction > 0)
    )
    send_mouse(session, MOUSE_MOVE_RELATIVE, -delta)
    wait_for_file(position, lambda point: (horizontal(point) - first) * direction < 0)
    print("PASS: the Wayland window observed both requested pointer directions", flush=True)


def verify_keyboard(session, guest):
    wait_for_file(guest / "keyboard-focused", lambda state: state == "yes")
    print("The Wayland text field has keyboard focus", flush=True)
    for char in MARKER:
        key = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=key))
    wait_for_file(guest / "keyboard", lambda line: line == MARKER)
    print("PASS: the controlled Wayland window received the exact keyboard marker", flush=True)


def show_target(session, guest, monitor):
    (guest / "show-target").touch()
    wait_for_file(guest / "target-visible", lambda state: state == "yes")
    session.wait_for("the first video frame", lambda msg: msg.HasField("video_frame"))
    # Focus the fullscreen test window from the local console before testing remote input.
    with virtual_console(monitor) as stream:
        click_guest(stream, (0.375, 0.5))


def verify_input(session, display, guest):
    failed = []
    for name, check in (
        ("keyboard", lambda: verify_keyboard(session, guest)),
        ("pointer", lambda: verify_pointer(session, display, guest / "position")),
    ):
        try:
            check()
        except TimeoutError as error:
            print(f"FAIL: {name}: {error}", flush=True)
            failed.append(name)
    if failed:
        raise RuntimeError(f"Wayland input assertions failed: {', '.join(failed)}")


def main():
    guest = Path(sys.argv[1])
    monitor = Path(sys.argv[2])
    os.environ["RD_E2E_PASSWORD"] = (guest / "password").read_text().strip()
    # Allow the installed host's three-minute portal wait to report its result.
    controller.TIMEOUT = 200
    with socket.create_connection((HOST, PORT), timeout=15) as sock:
        session = WaylandSession(sock, monitor if sys.argv[3] == "portal" else None)
        display = session.login()
        controller.TIMEOUT = EVENT_TIMEOUT
        print("PASS: the loopback controller authenticated to the guest", flush=True)
        show_target(session, guest, monitor)
        verify_input(session, display, guest)
        session.send(proto.Message(misc=proto.Misc(close_reason="Test completed")))


if __name__ == "__main__":
    main()
