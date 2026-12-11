"""RustDesk message framing and cursor evidence for the loopback tests."""

import hashlib
import secrets
import threading
import time

import message_pb2 as proto
import zstandard


TIMEOUT = 25
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
CURSOR_BYTES_LIMIT = 4 * 1024 * 1024
LOOPBACK = "127.0.0.1"
VERSION = "1.5.5"


def response(password, challenge):
    salted = hashlib.sha256(password.encode() + challenge.salt.encode()).digest()
    return hashlib.sha256(salted + challenge.challenge.encode()).digest()


class Channel:
    def __init__(self, sock):
        self.sock = sock
        self.send_lock = threading.Lock()

    def read(self, size, deadline):
        payload = bytearray()
        while len(payload) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out reading a loopback message")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(size - len(payload))
            if not chunk:
                raise EOFError("Loopback session was disconnected")
            payload.extend(chunk)
        return bytes(payload)

    def receive(self, deadline):
        first = self.read(1, deadline)
        header = first + self.read(first[0] & 3, deadline)
        size = int.from_bytes(header, "little") >> 2
        if size > MAX_MESSAGE_BYTES:
            raise ValueError("Loopback message exceeds the test size limit")
        return proto.Message.FromString(self.read(size, deadline))

    def send(self, **fields):
        payload = proto.Message(**fields).SerializeToString()
        extra = (max(0, len(payload).bit_length() - 6) + 7) // 8
        header = ((len(payload) << 2) | extra).to_bytes(1 + extra, "little")
        with self.send_lock:
            self.sock.sendall(header + payload)

    def until(self, description, predicate):
        deadline = time.monotonic() + TIMEOUT
        try:
            while True:
                message = self.receive(deadline)
                if message.HasField("test_delay") and not message.test_delay.from_client:
                    self.send(test_delay=message.test_delay)
                if message.misc.HasField("close_reason"):
                    raise ConnectionError(f"Peer closed the session before {description}")
                if predicate(message):
                    return message
        except TimeoutError as error:
            raise TimeoutError(f"No {description} arrived on the loopback session") from error


def login(channel, password, *, codec=proto.SupportedDecoding.Auto):
    challenge = channel.until("login challenge", lambda message: message.HasField("hash")).hash
    options = proto.OptionMessage(supported_decoding=proto.SupportedDecoding(ability_vp8=1, prefer=codec),
                                  disable_audio=proto.OptionMessage.Yes)
    channel.send(login_request=proto.LoginRequest(username=LOOPBACK, password=response(password, challenge),
                                                  my_id="pr80-observer", my_name="Cursor observer", version=VERSION,
                                                  session_id=secrets.randbits(63) + 1, option=options))
    reply = channel.until("login reply", lambda message: message.HasField("login_response")).login_response
    if not reply.HasField("peer_info"):
        raise ConnectionError("Cursor metadata observer could not authenticate")
    return reply.peer_info


def pixels(shape):
    return zstandard.ZstdDecompressor().decompress(shape.colors, max_output_size=CURSOR_BYTES_LIMIT)


def variant(shape):
    return {"size": [shape.width, shape.height], "density": shape.scale,
            "hotspot": [shape.hotx, shape.hoty], "pixels_sha256": hashlib.sha256(pixels(shape)).hexdigest()}
