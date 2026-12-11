"""Send ordinary remote input to a throwaway guest after password authentication."""

import os
from pathlib import Path
import socket
import sys
import time

import controller
from controller import HOST, PORT, LEFT_DOWN, LEFT_UP, MOUSE_MOVE, Session, proto
from wayland_consent import approve_screen_share

MARKER = "pr119wayland"
EVENT_TIMEOUT = 8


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


def move(session, x, y, mask=MOUSE_MOVE):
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


def verify_input(session, display, guest):
    position = guest / "position"
    (guest / "show-target").touch()
    wait_for_file(guest / "target-visible", lambda state: state == "yes")
    initial = position.read_text().strip()
    idle = {"ready", initial}
    # The compositor can start its pointer at the center of the display.
    x = display.x + display.width // 4
    y = display.y + display.height // 3
    move(session, x, y)
    first = wait_for_file(position, lambda point: point not in idle)
    move(session, x + display.width // 2, y)
    wait_for_file(position, lambda point: point not in idle | {first})
    print("PASS: the controlled Wayland window reported both remote pointer moves", flush=True)

    move(session, x, y, LEFT_DOWN)
    move(session, x, y, LEFT_UP)
    for char in MARKER:
        key = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=key))
    wait_for_file(guest / "keyboard", lambda line: line == MARKER)
    print("PASS: the controlled Wayland window received the exact keyboard marker", flush=True)


def main():
    guest = Path(sys.argv[1])
    monitor = Path(sys.argv[2]) if sys.argv[3] == "portal" else None
    os.environ["RD_E2E_PASSWORD"] = (guest / "password").read_text().strip()
    # Allow the installed host's three-minute portal wait to report its result.
    controller.TIMEOUT = 200
    with socket.create_connection((HOST, PORT), timeout=15) as sock:
        session = WaylandSession(sock, monitor)
        display = session.login()
        print("PASS: the loopback controller authenticated to the guest", flush=True)
        verify_input(session, display, guest)
        session.send(proto.Message(misc=proto.Misc(close_reason="Test completed")))


if __name__ == "__main__":
    main()
