import hashlib
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import time

from imageio_ffmpeg import get_ffmpeg_exe
import message_pb2 as proto


HOST = "127.0.0.1"
PORT = 21118
TIMEOUT = 45
IVF_HEADER_LENGTH = 32
PIXEL_BYTES = 3
MIN_BRIGHT_CHANNEL = 140
MAX_DARK_CHANNEL = 85
CENTER_CROP = "crop=2:2"
CONSENT_SAMPLE = "scale=32:24:flags=area"
MIN_BRIGHT_CONSENT_PIXELS = 8
MOUSE_MOVE = 0
LEFT_DOWN = 9
LEFT_UP = 10
DISCONNECT_READ_SIZE = 8192
STANDARD_RECONNECTS = 2


class Session:
    def __init__(self, sock):
        self.sock = sock
        self.portable = False

    def read_exactly(self, count, deadline):
        payload = bytearray()
        while len(payload) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out receiving a RustDesk message")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(count - len(payload))
            if not chunk:
                raise ConnectionError("The RustDesk host closed the connection")
            payload.extend(chunk)
        return bytes(payload)

    def receive(self, deadline):
        first = self.read_exactly(1, deadline)
        extra = first[0] & 3
        header = first + self.read_exactly(extra, deadline)
        size = int.from_bytes(header, "little") >> 2
        return proto.Message.FromString(self.read_exactly(size, deadline))

    def send(self, message):
        payload = message.SerializeToString()
        extra = (max(0, len(payload).bit_length() - 6) + 7) // 8
        header = ((len(payload) << 2) | extra).to_bytes(extra + 1, "little")
        self.sock.settimeout(TIMEOUT)
        self.sock.sendall(header + payload)

    def wait_for(self, description, predicate):
        deadline = time.monotonic() + TIMEOUT
        try:
            while True:
                msg = self.receive(deadline)
                if msg.misc.HasField("portable_service_running"):
                    self.portable = msg.misc.portable_service_running
                if msg.HasField("test_delay") and not msg.test_delay.from_client:
                    self.send(proto.Message(test_delay=msg.test_delay))
                if msg.misc.HasField("close_reason"):
                    raise ConnectionError(f"RustDesk closed the connection: {msg.misc.close_reason}")
                if predicate(msg):
                    return msg
        except TimeoutError as err:
            raise TimeoutError(f"Timed out waiting for {description}") from err

    def login(self):
        challenge = self.wait_for("login challenge", lambda msg: msg.HasField("hash")).hash
        password = os.environ["RD_E2E_PASSWORD"].encode()
        salted = hashlib.sha256(password + challenge.salt.encode()).digest()
        response = hashlib.sha256(salted + challenge.challenge.encode()).digest()
        decoding = proto.SupportedDecoding(ability_vp8=1, prefer=proto.SupportedDecoding.VP8)
        options = proto.OptionMessage(supported_decoding=decoding, disable_audio=proto.OptionMessage.Yes)
        login = proto.LoginRequest(
            username=HOST,
            password=response,
            my_id="pr116-e2e-controller",
            my_name="E2E controller",
            session_id=secrets.randbits(63) + 1,
            version="1.5.5",
            option=options,
        )
        self.send(proto.Message(login_request=login))
        reply = self.wait_for("login response", lambda msg: msg.HasField("login_response")).login_response
        if not reply.HasField("peer_info"):
            raise RuntimeError(f"RustDesk login rejected: {reply.error}")
        return reply.peer_info.displays[reply.peer_info.current_display]

    def elevate(self):
        logon = proto.ElevationRequestWithLogon(
            username=os.environ["RD_E2E_ADMIN"], password=os.environ["RD_E2E_ADMIN_PASSWORD"]
        )
        elevation = proto.Misc(elevation_request=proto.ElevationRequest(logon=logon))
        self.send(proto.Message(misc=elevation))
        reply = self.wait_for("elevation response", lambda msg: msg.misc.HasField("elevation_response"))
        if reply.misc.elevation_response:
            raise RuntimeError(f"RustDesk elevation rejected: {reply.misc.elevation_response}")

    def wait_for_portable_service(self):
        if not self.portable:
            self.wait_for("portable service to become active", lambda _: self.portable)

    def disconnect(self):
        self.send(proto.Message(misc=proto.Misc(close_reason="E2E session completed")))
        deadline = time.monotonic() + TIMEOUT
        while (remaining := deadline - time.monotonic()) > 0:
            self.sock.settimeout(remaining)
            if not self.sock.recv(DISCONNECT_READ_SIZE):
                return
        raise TimeoutError("RustDesk did not close the first session")

    def press_marker_key(self, display):
        x = display.x + display.width // 2
        y = display.y + display.height // 2
        for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
            self.send(proto.Message(mouse_event=proto.MouseEvent(mask=mask, x=x, y=y)))
        self.press_key(proto.F8)
        marker = Path(os.environ["RD_E2E_CASE_ROOT"]) / "marker-changed"
        deadline = time.monotonic() + TIMEOUT
        while not marker.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("The marker did not receive remote F8")
            time.sleep(0.25)

    def press_key(self, control_key):
        key = proto.KeyEvent(press=True, control_key=control_key, mode=proto.Legacy)
        self.send(proto.Message(key_event=key))

    def expect_consent_frame(self, display):
        self.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        keyframes = 0
        most_bright_pixels = 0

        def matches(message):
            nonlocal keyframes, most_bright_pixels
            for frame in message.video_frame.vp8s.frames:
                if frame.key:
                    pixels = decode_frame(frame.data, display, CONSENT_SAMPLE)
                    bright_pixels = sum(
                        min(pixels[index:index + PIXEL_BYTES]) > MIN_BRIGHT_CHANNEL
                        for index in range(0, len(pixels), PIXEL_BYTES)
                    )
                    keyframes += 1
                    most_bright_pixels = max(most_bright_pixels, bright_pixels)
                    if bright_pixels >= MIN_BRIGHT_CONSENT_PIXELS:
                        return True
            return False

        try:
            self.wait_for("decoded Windows consent dialog", matches)
        except TimeoutError as error:
            raise RuntimeError(
                f"{error}. Decoded keyframes: {keyframes}; brightest sample: {most_bright_pixels} pixels."
            ) from error

    def expect_marker(self, display, changed):
        self.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        last_codec = None
        last_pixel = None

        def matches_marker(message):
            nonlocal last_codec, last_pixel
            if not message.HasField("video_frame"):
                return False
            last_codec = message.video_frame.WhichOneof("union")
            for frame in message.video_frame.vp8s.frames:
                if frame.key:
                    last_pixel = decode_frame(frame.data, display, CENTER_CROP)[:PIXEL_BYTES]
                    return marker_matches(last_pixel, changed)
            return False

        color = "magenta" if changed else "green"
        try:
            self.wait_for(f"decoded {color} marker", matches_marker)
        except TimeoutError as err:
            raise RuntimeError(f"{err}. Last video codec: {last_codec}, center RGB: {last_pixel}") from err


def decode_frame(payload, display, video_filter):
    header = struct.pack(
        "<4sHH4sHHIIII", b"DKIF", 0, IVF_HEADER_LENGTH, b"VP80",
        display.width, display.height, 30, 1, 1, 0,
    )
    ivf = header + struct.pack("<IQ", len(payload), 0) + payload
    decoded = subprocess.run(
        [get_ffmpeg_exe(), "-v", "error", "-f", "ivf", "-i", "pipe:0", "-vf", video_filter,
         "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
        input=ivf, capture_output=True, timeout=TIMEOUT, check=True,
    ).stdout
    if len(decoded) < PIXEL_BYTES:
        raise RuntimeError("FFmpeg returned no pixels for the desktop video keyframe")
    return decoded


def marker_matches(pixel, changed):
    red, green, blue = pixel
    if changed:
        return min(red, blue) > MIN_BRIGHT_CHANNEL and green < MAX_DARK_CHANNEL
    return green > MIN_BRIGHT_CHANNEL and max(red, blue) < MAX_DARK_CHANNEL


def host_check(phase, script="host.ps1"):
    case_root = Path(os.environ["RD_E2E_CASE_ROOT"])
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-File", str(case_root / script),
         "-Phase", phase, "-CaseRoot", str(case_root)],
        timeout=TIMEOUT + 10, check=True,
    )


def verify_secure_desktop(session, display):
    host_check("Start", "consent.ps1")
    host_check("Wait", "consent.ps1")
    try:
        session.expect_consent_frame(display)
        host_check("Wait", "consent.ps1")
        print("PASS: Decoded video of the active secure desktop.", flush=True)
    except RuntimeError as error:
        print(f"Secure-desktop video failed: {error}", flush=True)
        raise
    finally:
        session.press_key(proto.Escape)
        host_check("ConfirmCancellation", "consent.ps1")
        session.expect_marker(display, changed=True)
        print("PASS: Remote Escape dismissed the consent dialog and capture resumed.", flush=True)


def run_session(reconnected):
    with socket.create_connection((HOST, PORT), timeout=TIMEOUT) as sock:
        session = Session(sock)
        display = session.login()
        print(f"Authenticated a loopback session with a {display.width}x{display.height} desktop.", flush=True)
        if os.environ["RD_E2E_CASE"] == "standard":
            session.elevate()
            print("RustDesk accepted the authorized elevation request.", flush=True)
        session.wait_for_portable_service()
        host_check("CheckService")
        session.expect_marker(display, changed=reconnected)
        if reconnected:
            print("PASS: Reconnect decoded the desktop through the portable service.", flush=True)
            session.disconnect()
            return

        print("PASS: Initial connection decoded the desktop through the portable service.", flush=True)
        session.press_marker_key(display)
        session.expect_marker(display, changed=True)
        print("PASS: Remote F8 reached the marker and changed the decoded desktop.", flush=True)
        if os.environ["RD_E2E_SUITE"] == "secure-desktop":
            verify_secure_desktop(session, display)
        session.disconnect()


def main():
    run_session(reconnected=False)
    host_check("WaitForDisconnect")
    if os.environ["RD_E2E_SUITE"] == "secure-desktop":
        return
    reconnects = STANDARD_RECONNECTS if os.environ["RD_E2E_CASE"] == "standard" else 1
    for _ in range(reconnects):
        run_session(reconnected=True)
        host_check("WaitForDisconnect")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"{type(error).__name__}: {error}", flush=True)
        sys.exit(1)
