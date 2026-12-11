"""Observe cursor metadata on loopback and serve a controlled replay sequence."""

from contextlib import contextmanager
import hashlib
import queue
import secrets
import socket
import subprocess
import threading
import time

import message_pb2 as proto
import zstandard

from desktop import PORT
from fixture import HOST_SIZE, make_cursor, make_frame


TIMEOUT = 25
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
CURSOR_BYTES_LIMIT = 4 * 1024 * 1024
LOOPBACK = "127.0.0.1"
VERSION = "1.5.5"
REPLAY_IDS = {"custom32": 80001, "custom64": 80002}
DUAL_CURSOR_ID = 80003
REPLAY_DENSITY = 2
IVF_FILE_HEADER = 32
IVF_FRAME_HEADER = 12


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


def login(channel, password):
    challenge = channel.until("login challenge", lambda message: message.HasField("hash")).hash
    options = proto.OptionMessage(supported_decoding=proto.SupportedDecoding(ability_vp8=1),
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


def cursor_data(cursor_id, source, density):
    width, height = source.image.size
    hotx, hoty = source.hotspot
    return proto.CursorData(id=cursor_id, width=width, height=height, hotx=hotx, hoty=hoty,
                            scale=density, colors=zstandard.ZstdCompressor().compress(source.image.tobytes()))


def observe(password, source, expected_density):
    with socket.create_connection((LOOPBACK, PORT), timeout=TIMEOUT) as sock:
        channel = Channel(sock)
        peer = login(channel, password)
        target = channel.until("matching source cursor pixels", lambda message: matches(message, source)).cursor_data
        shape = target.high_resolution if target.HasField("high_resolution") else target
        if shape.scale != expected_density:
            raise AssertionError(f"Wire cursor density {shape.scale}, expected {expected_density}")
        channel.send(misc=proto.Misc(close_reason="Metadata sampled"))
    display = peer.displays[peer.current_display]
    return {"cursor_id": target.id, "version": peer.version, "outer": variant(target),
            "high_resolution": variant(target.high_resolution) if target.HasField("high_resolution") else None,
            "display": {"size": [display.width, display.height], "scale": display.scale}}


def matches(message, source):
    if not message.HasField("cursor_data"):
        return False
    outer = message.cursor_data
    shape = outer.high_resolution if outer.HasField("high_resolution") else outer
    return ((shape.width, shape.height) == source.image.size and (shape.hotx, shape.hoty) == source.hotspot
            and pixels(shape) == source.image.tobytes())


def video_frame():
    ivf = subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb24",
                          "-video_size", f"{HOST_SIZE[0]}x{HOST_SIZE[1]}", "-i", "pipe:0",
                          "-frames:v", "1", "-c:v", "libvpx", "-f", "ivf", "pipe:1"],
                         input=make_frame().tobytes(), capture_output=True, check=True, timeout=TIMEOUT).stdout
    size = int.from_bytes(ivf[IVF_FILE_HEADER:IVF_FILE_HEADER + 4], "little")
    frame = ivf[IVF_FILE_HEADER + IVF_FRAME_HEADER:]
    if ivf[:4] != b"DKIF" or size != len(frame) or not frame:
        raise ValueError("The replay fixture did not encode a complete VP8 frame")
    return proto.VideoFrame(vp8s=proto.EncodedVideoFrames(frames=[proto.EncodedVideoFrame(data=frame, key=True)]))


class Replay:
    def __init__(self, password, *, capture_mouse):
        self.password = password
        self.capture_mouse = capture_mouse
        self.mouse_events = []
        self.ready = queue.Queue()
        self.writes = []
        self.ended = threading.Event()

    def serve(self, listening_socket):
        try:
            sock, _ = listening_socket.accept()
            with sock:
                channel = Channel(sock)
                self.authenticate(channel)
                self.ready.put(channel)
                self.stream(channel)
        except (OSError, EOFError, ValueError, AssertionError, subprocess.SubprocessError) as error:
            self.ready.put(error)

    def authenticate(self, channel):
        challenge = proto.Hash(salt=secrets.token_hex(8), challenge=secrets.token_hex(8))
        channel.send(hash=challenge)
        login_request = channel.until("replay viewer login", lambda message: message.HasField("login_request")).login_request
        if not secrets.compare_digest(login_request.password, response(self.password, challenge)):
            raise ValueError("Replay viewer did not authenticate")
        display = proto.DisplayInfo(width=HOST_SIZE[0], height=HOST_SIZE[1], name="Fixture", online=True, scale=1)
        peer = proto.PeerInfo(username="fixture", hostname="cursor-replay", platform="Linux", displays=[display],
                              version=VERSION, encoding=proto.SupportedEncoding(vp8=True))
        channel.send(login_response=proto.LoginResponse(peer_info=peer))

    def stream(self, channel):
        video = video_frame()
        while not self.ended.is_set():
            channel.send(video_frame=video)
            deadline = time.monotonic() + 0.15
            while time.monotonic() < deadline:
                if not socket_ready(channel.sock, deadline - time.monotonic()):
                    break
                message = channel.receive(time.monotonic() + TIMEOUT)
                if message.HasField("test_delay") and message.test_delay.from_client:
                    channel.send(test_delay=message.test_delay)
                if self.capture_mouse and message.HasField("mouse_event"):
                    event = message.mouse_event
                    self.mouse_events.append((event.mask, event.x, event.y))

    def connection(self):
        if not hasattr(self, "channel"):
            self.channel = self.ready.get(timeout=TIMEOUT)
        if isinstance(self.channel, Exception):
            raise self.channel
        return self.channel

    def show(self, name):
        cursor_id = REPLAY_IDS[name]
        source = make_cursor(name, REPLAY_DENSITY)
        data = cursor_data(cursor_id, source, REPLAY_DENSITY)
        self.connection().send(cursor_data=data)
        self.writes.append({"message": "CursorData", "id": cursor_id, **variant(data)})

    def show_id(self, cursor_id):
        self.connection().send(cursor_id=cursor_id)
        self.writes.append({"message": "CursorId", "id": cursor_id})

    def show_variants(self, *, outer, physical):
        data = cursor_data(DUAL_CURSOR_ID, outer, 0)
        data.high_resolution.CopyFrom(cursor_data(DUAL_CURSOR_ID, physical, REPLAY_DENSITY))
        self.connection().send(cursor_data=data)
        measurement = {"id": data.id, "outer": variant(data), "high_resolution": variant(data.high_resolution)}
        self.writes.append({"message": "CursorData", **measurement})
        return measurement


def socket_ready(sock, timeout):
    import select
    return timeout > 0 and bool(select.select([sock], [], [], timeout)[0])


@contextmanager
def replay_peer(password, *, capture_mouse=False):
    fixture = Replay(password, capture_mouse=capture_mouse)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((LOOPBACK, PORT))
        listener.listen(1)
        listener.settimeout(TIMEOUT)
        worker = threading.Thread(target=fixture.serve, args=(listener,), daemon=True)
        worker.start()
        try:
            yield fixture
        finally:
            fixture.ended.set()
            worker.join(timeout=TIMEOUT)
