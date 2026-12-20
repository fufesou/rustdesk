"""Check Legacy input via a disposable SDDM theme and RustDesk's video stream."""
import os
from pathlib import Path
import socket
import subprocess
import time

from capture import verify_capture
from controller import (CENTER_CROP, HOST, PORT, LEFT_DOWN, LEFT_UP, MOUSE_MOVE,
                        Session, decode_frame, proto)

guest = Path(os.environ["RUNNER_TEMP"]) / "guest"
os.environ["RD_E2E_PASSWORD"] = (guest / "share/password").read_text().strip()


def activate_physical_keyboard():
    subprocess.run([
        "ssh", "-i", str(guest / "key"), "-p", "2222", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={guest / 'known_hosts'}",
        "e2e@127.0.0.1", "bash /mnt/pr118/guest_desktop.sh legacy wayland us-sway devices",
    ], check=True, timeout=15)
    # A physical Shift tap selects the German keyboard without entering text.
    with socket.socket(socket.AF_UNIX) as monitor:
        monitor.settimeout(5)
        monitor.connect(str(guest / "monitor"))
        monitor.recv(4096)
        monitor.sendall(b"sendkey shift 120\n")
        time.sleep(1.5)


def check_text(session, display):
    session.wait_for("first video frame", lambda msg: msg.HasField("video_frame"))
    for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
        click = proto.MouseEvent(mask=mask, x=display.x + display.width // 3,
                                 y=display.y + display.height // 3)
        session.send(proto.Message(mouse_event=click))
        time.sleep(0.15)
    session.expect_marker(display, False)
    print("PASS: focused empty SDDM QtQuick field", flush=True)
    verify_capture(guest / "monitor", "drm")
    if os.environ["LAYOUT"] == "us-sway":
        activate_physical_keyboard()
    for char in "-/yz@":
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
            if red < 85 and min(green, blue) > 140:
                raise AssertionError("SDDM received / as the first character instead of -")
            if red > 140 and max(green, blue) < 85:
                raise AssertionError('Reproduced #17744: SDDM received ß-zy" instead of -/yz@')
            if min(red, blue) > 140 and green < 85:
                return True
        return False

    session.wait_for("the exact -/yz@ text in the SDDM field", matches)
    print("PASS: SDDM received -/yz@ via Legacy", flush=True)


with socket.create_connection((HOST, PORT), timeout=15) as sock:
    session = Session(sock)
    display = session.login()
    check_text(session, display)
    session.send(proto.Message(misc=proto.Misc(close_reason="Test completed")))
