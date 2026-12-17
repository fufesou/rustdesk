"""Observe cursor metadata on loopback and serve a controlled replay sequence."""

from contextlib import contextmanager
import queue
import secrets
import socket
import subprocess
import threading
import time

import message_pb2 as proto
import zstandard

from scene import HOST_SIZE, PORT, make_cursor, make_frame
from wire import Channel, LOOPBACK, TIMEOUT, VERSION, login, pixels, response, variant


REPLAY_IDS = {"custom32": 80001, "custom64": 80002}
DUAL_CURSOR_ID = 80003
REPLAY_DENSITY = 2
IVF_FILE_HEADER = 32
IVF_FRAME_HEADER = 12
MOVE = 0
MOUSE_KIND_BITS = 3
LEFT = 1 << MOUSE_KIND_BITS
LEFT_DOWN = LEFT | 1
LEFT_UP = LEFT | 2


def check_click(events, start, target, *, tolerance, click, wait_for):
    # Button packets have no coordinates. Use the last received movement at each button change.
    def moved():
        positions = [(x, y) for mask, x, y in events[start:] if mask == MOVE]
        if positions and all(abs(actual - expected) <= tolerance for actual, expected in zip(positions[-1], target)):
            return positions[-1]
        return None

    position = wait_for(f"The protocol peer did not receive motion to {target}", moved)
    start = len(events)
    click()
    buttons = wait_for("The protocol peer did not receive a left-button release",
                       lambda: observed_click(events[start:], position))
    assert [event["mask"] for event in buttons] == [LEFT_DOWN, LEFT_UP], buttons
    assert all(abs(event["x"] - target[0]) <= tolerance and abs(event["y"] - target[1]) <= tolerance
               for event in buttons), buttons
    return buttons


def observed_click(events, position):
    buttons = []
    for mask, x, y in events:
        if mask == MOVE:
            position = (x, y)
        elif mask in (LEFT_DOWN, LEFT_UP):
            buttons.append({"mask": mask, "x": position[0], "y": position[1]})
    return buttons if buttons and buttons[-1]["mask"] == LEFT_UP else None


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


def video_frame(ffmpeg):
    ivf = subprocess.run([ffmpeg, "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb24",
                          "-video_size", f"{HOST_SIZE[0]}x{HOST_SIZE[1]}", "-i", "pipe:0",
                          "-frames:v", "1", "-c:v", "libvpx", "-f", "ivf", "pipe:1"],
                         input=make_frame().tobytes(), capture_output=True, check=True, timeout=TIMEOUT).stdout
    size = int.from_bytes(ivf[IVF_FILE_HEADER:IVF_FILE_HEADER + 4], "little")
    frame = ivf[IVF_FILE_HEADER + IVF_FRAME_HEADER:]
    if ivf[:4] != b"DKIF" or size != len(frame) or not frame:
        raise ValueError("The replay fixture did not encode a complete VP8 frame")
    return proto.VideoFrame(vp8s=proto.EncodedVideoFrames(frames=[proto.EncodedVideoFrame(data=frame, key=True)]))


class Replay:
    def __init__(self, password, *, capture_mouse, legacy_mac, ffmpeg, displays):
        self.password = password
        self.ffmpeg = ffmpeg
        self.capture_mouse = capture_mouse
        self.legacy_mac = legacy_mac
        self.displays = displays
        self.streaming = (0,)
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
        peer = proto.PeerInfo(username="fixture", hostname="cursor-replay", platform="Linux", displays=self.displays or [display],
                              version=VERSION, encoding=proto.SupportedEncoding(vp8=True))
        if self.legacy_mac:
            peer.platform = "Mac OS"
            peer.version = "1.4.9"
            peer.displays[0].scale = REPLAY_DENSITY
        channel.send(login_response=proto.LoginResponse(peer_info=peer))

    def stream(self, channel):
        video = video_frame(self.ffmpeg)
        while not self.ended.is_set():
            for index in self.streaming:
                video.display = index
                channel.send(video_frame=video)
            deadline = time.monotonic() + 0.15
            while time.monotonic() < deadline:
                if not socket_ready(channel.sock, deadline - time.monotonic()):
                    break
                message = channel.receive(time.monotonic() + TIMEOUT)
                if message.HasField("test_delay") and message.test_delay.from_client:
                    channel.send(test_delay=message.test_delay)
                if self.displays and message.misc.capture_displays.set:
                    self.streaming = tuple(message.misc.capture_displays.set)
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
        if not self.legacy_mac:
            data.high_resolution.CopyFrom(cursor_data(DUAL_CURSOR_ID, physical, REPLAY_DENSITY))
        self.connection().send(cursor_data=data)
        measurement = {"id": data.id, "outer": variant(data),
                       "high_resolution": variant(data.high_resolution) if data.HasField("high_resolution") else None}
        self.writes.append({"message": "CursorData", **measurement})
        return measurement


def socket_ready(sock, timeout):
    import select
    return timeout > 0 and bool(select.select([sock], [], [], timeout)[0])


@contextmanager
def replay_peer(password, *, capture_mouse=False, legacy_mac=False, ffmpeg="ffmpeg", displays=None, address=LOOPBACK):
    fixture = Replay(password, capture_mouse=capture_mouse, legacy_mac=legacy_mac, ffmpeg=ffmpeg, displays=displays)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((address, PORT))
        listener.listen(1)
        listener.settimeout(TIMEOUT)
        worker = threading.Thread(target=fixture.serve, args=(listener,), daemon=True)
        worker.start()
        try:
            yield fixture
        finally:
            fixture.ended.set()
            worker.join(timeout=TIMEOUT)
