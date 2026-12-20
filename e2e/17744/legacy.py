"""Check Legacy input via a disposable SDDM theme and RustDesk's video stream."""
import os
from pathlib import Path
import socket
import time

from capture import verify_capture
from controller import CENTER_CROP, HOST, PORT, Session, decode_frame, proto

guest = Path(os.environ["RUNNER_TEMP"]) / "guest"
os.environ["RD_E2E_PASSWORD"] = (guest / "share/password").read_text().strip()


def check_text(session, display):
    session.expect_marker(display, False)
    print("PASS: focused empty SDDM QtQuick field", flush=True)
    verify_capture(guest / "monitor", "drm")
    for char in "-/yz":
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.15)
    time.sleep(0.6)
    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))

    def matches(message):
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if not frame.key:
                continue
            red, green, blue = decode_frame(frame.data, display, CENTER_CROP)[:3]
            if red > 140 and max(green, blue) < 85:
                raise AssertionError("Reproduced #17744: SDDM received ß-zy instead of -/yz")
            if min(red, blue) > 140 and green < 85:
                return True
        return False

    session.wait_for("the exact -/yz text in the SDDM field", matches)
    print("PASS: SDDM received -/yz via Legacy", flush=True)


with socket.create_connection((HOST, PORT), timeout=15) as sock:
    session = Session(sock)
    display = session.login()
    check_text(session, display)
    session.send(proto.Message(misc=proto.Misc(close_reason="Test completed")))
