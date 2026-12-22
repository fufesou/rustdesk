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
SAMPLE = "ßäöü-/yz@"


def check_caps_lock(expected):
    assert expected in ("on", "off")
    subprocess.run([
        "ssh", "-i", str(guest / "key"), "-p", "2222", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={guest / 'known_hosts'}",
        "e2e@127.0.0.1", "bash /mnt/pr118/guest_desktop.sh legacy wayland de caps", expected,
    ], check=True, timeout=15)


def prepare_caps_lock():
    check_caps_lock("off")
    if os.environ["CAPS_LOCK"] == "off":
        return
    assert os.environ["CAPS_LOCK"] == "on"
    # Toggle the VM's local keyboard without sending RustDesk a priming key.
    with socket.socket(socket.AF_UNIX) as monitor:
        monitor.settimeout(5)
        monitor.connect(str(guest / "monitor"))
        monitor.recv(4096)
        monitor.sendall(b"sendkey caps_lock 120\n")
        time.sleep(0.4)
    check_caps_lock("on")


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
    prepare_caps_lock()
    for index, char in enumerate(SAMPLE):
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.15)
        if index == 0:
            print(f"First Legacy event: {chr(event.chr)}, press={event.press}, modifiers={len(event.modifiers)}")
            check_caps_lock("off")
            expect_text(session, display, first=True)
    time.sleep(0.6)
    expect_text(session, display, first=False)


def expect_text(session, display, first):
    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))

    def matches(message):
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if not frame.key:
                continue
            red, green, blue = decode_frame(frame.data, display, CENTER_CROP)[:3]
            if red > 140 and max(green, blue) < 85:
                raise AssertionError("Unexpected prefix in the public German input field")
            if first and blue > 140 and max(red, green) < 85:
                return True
            if not first and min(red, blue) > 140 and green < 85:
                return True
        return False

    expected = SAMPLE[:1] if first else SAMPLE
    session.wait_for(f"the exact {expected} text in the SDDM field", matches)
    print(f"PASS: SDDM received {expected} via Legacy", flush=True)


with socket.create_connection((HOST, PORT), timeout=15) as sock:
    session = Session(sock)
    display = session.login()
    check_text(session, display)
    session.send(proto.Message(misc=proto.Misc(close_reason="Test completed")))
