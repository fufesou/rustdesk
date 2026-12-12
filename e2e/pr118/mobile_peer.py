"""Observe authenticated RustDesk scroll messages from a native mobile build."""

import hashlib
import hmac
import json
from pathlib import Path
import secrets
import socket
import sys
import time

PORT = 21120
WAIT_SECONDS = 50
HEADER_BITS = 2
HEADER_MASK = (1 << HEADER_BITS) - 1
BITS_PER_BYTE = 8
MAX_PACKET = 64 * 1024
SECRET_BYTES = 16
WHEEL = 3
HIGH_RESOLUTION = 6
SMOOTH = 7
MOUSE_TYPE_MASK = 0x7
DELTA = (2, -3)
DISPLAY_SIZE = (1280, 800)


def send(connection, message):
    payload = message.SerializeToString()
    length = len(payload) << HEADER_BITS
    width = max(1, (length.bit_length() + BITS_PER_BYTE - 1) // BITS_PER_BYTE)
    connection.sendall((length | (width - 1)).to_bytes(width, "little") + payload)


def read_exact(stream, size):
    payload = stream.read(size)
    if len(payload) != size:
        raise ConnectionError("The mobile peer ended the stream prematurely")
    return payload


def receive(connection, stream, deadline):
    from message_pb2 import Message

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("The mobile probe did not send all scroll events")
    connection.settimeout(remaining)
    first = read_exact(stream, 1)
    header = first + read_exact(stream, first[0] & HEADER_MASK)
    size = int.from_bytes(header, "little") >> HEADER_BITS
    if size > MAX_PACKET:
        raise ValueError(f"Unexpected mobile probe packet size: {size}")
    message = Message()
    message.ParseFromString(read_exact(stream, size))
    return message


def authenticate(connection, receive_message, config):
    from message_pb2 import Message

    salt, challenge = secrets.token_hex(SECRET_BYTES), secrets.token_hex(SECRET_BYTES)
    message = Message()
    message.hash.salt = salt
    message.hash.challenge = challenge
    send(connection, message)
    while True:
        login = receive_message()
        if login.HasField("login_request"):
            break
    salted = hashlib.sha256((config["PR118_PASSWORD"] + salt).encode()).digest()
    expected = hashlib.sha256(salted + challenge.encode()).digest()
    if not hmac.compare_digest(login.login_request.password, expected):
        raise PermissionError("The mobile probe did not authenticate")
    # The pinned whoami crate reports the iOS target as "Unknown: iOS".
    expected_platform = {"Android": "Android", "iOS": "Unknown: iOS"}[config["PR118_PLATFORM"]]
    if login.login_request.my_platform != expected_platform:
        raise AssertionError(f"Unexpected probe platform: {login.login_request.my_platform}")

    response = Message()
    peer = response.login_response.peer_info
    peer.platform = "Linux"
    peer.version = "1.5.5"
    peer.hostname = "Trackpad test receiver"
    peer.displays.add(width=DISPLAY_SIZE[0], height=DISPLAY_SIZE[1])
    send(connection, response)


def assert_scroll(receive_message):
    forward = [(HIGH_RESOLUTION, *DELTA), (SMOOTH, *DELTA), (WHEEL, -1, 0), (WHEEL, 0, 1)]
    reverse = [(kind, -x, -y) for kind, x, y in forward]
    for wanted in forward + reverse:
        while True:
            message = receive_message()
            if message.HasField("mouse_event"):
                break
        event = message.mouse_event
        received = (event.mask & MOUSE_TYPE_MASK, event.x, event.y)
        if received != wanted:
            raise AssertionError(f"Expected mobile scroll {wanted}, received {received}")
        print(f"Native scroll type {received[0]}: axes {received[1:]}", flush=True)


def serve(config, ready):
    settings = json.loads(config.read_text())
    with socket.create_server(("127.0.0.1", PORT)) as server:
        server.settimeout(WAIT_SECONDS)
        deadline = time.monotonic() + WAIT_SECONDS
        ready.touch()
        connection, _ = server.accept()
        with connection, connection.makefile("rb") as stream:
            def receive_message():
                return receive(connection, stream, deadline)

            authenticate(connection, receive_message, settings)
            assert_scroll(receive_message)


def configure(path, platform):
    host = {"Android": "10.0.2.2", "iOS": "127.0.0.1"}[platform]
    path.touch(mode=0o600, exist_ok=False)
    path.write_text(json.dumps({
        "PR118_ADDRESS": f"{host}:{PORT}",
        "PR118_PASSWORD": secrets.token_hex(SECRET_BYTES),
        "PR118_PLATFORM": platform,
    }))


if __name__ == "__main__":
    mode, config, argument = sys.argv[1:]
    if mode == "configure":
        configure(Path(config), argument)
    elif mode == "serve":
        serve(Path(config), Path(argument))
    else:
        raise ValueError(f"Unknown mobile peer mode: {mode}")
