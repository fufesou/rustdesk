"""Verify native GDM login, GNOME Wayland text entry and reconnect after logout."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from capture import verify_capture
from controller import HOST, PORT, Session, decode_frame, proto

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
TEXT = "-/yz@"


def guest(phase):
    subprocess.run(SSH + ["bash /mnt/pr118/guest_desktop.sh", phase], check=True, timeout=200)


def connect(sock):
    sock.settimeout(20)
    sock.connect((HOST, PORT))
    session = Session(sock)
    display = session.login()
    session.wait_for("first video frame", lambda msg: msg.HasField("video_frame"))
    verify_capture(GUEST / "monitor", "drm")
    return session, display


def type_text(session, text):
    for char in text:
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.14)


def wait_for_password_prompt(session, display):
    # Only inspect pre-login frames in memory. Never print the image or OCR text.
    def password_field(message):
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if frame.key:
                pixels = decode_frame(frame.data, display, "scale=1920:1440:flags=lanczos,negate")
                ppm = b"P6\n1920 1440\n255\n" + pixels
                ocr = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11"],
                                     input=ppm, capture_output=True, check=True, timeout=10)
                text = ocr.stdout.lower()
                if b"password" in text or b"passwort" in text:
                    return True
                time.sleep(0.4)
                session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        return False

    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
    session.wait_for("GDM password field in the remote video", password_field)
    print("PASS: confirmed GDM password prompt in the remote video")


def login(password):
    guest("greeter")
    with socket.socket() as sock:
        session, display = connect(sock)
        time.sleep(2)
        type_text(session, "rdtester")
        session.press_key(proto.Return)
        time.sleep(1)
        wait_for_password_prompt(session, display)
        type_text(session, password)
        session.press_key(proto.Return)
        print("Submitted a disposable account through the native GDM prompt")
        time.sleep(2)
    guest("user")
    print("PASS: GDM accepted the Legacy login and opened GNOME Wayland")


def check_desktop():
    with socket.socket() as sock:
        session, display = connect(sock)
        session.press_key(proto.Escape)
        time.sleep(1)
        guest("target")
        session.expect_marker(display, False)
        print("PASS: focused empty GTK entry on GNOME Wayland")
        type_text(session, TEXT)
        time.sleep(0.6)
        session.expect_marker(display, True)
        print("PASS: GNOME Wayland received the exact Legacy text -/yz@")
        session.disconnect()


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    plain = os.environ["SCENARIO"] == "candidate-plain-login"
    print("GDM scenario: ASCII login control" if plain else "GDM scenario: layout-sensitive login")
    password = secrets.token_hex(10) + ("" if plain else TEXT)
    subprocess.run(SSH + ["sudo chpasswd"], input=f"rdtester:{password}\n",
                   text=True, check=True, timeout=15)
    for cycle in (1, 2):
        print(f"GDM login and desktop check {cycle}/2")
        login(password)
        check_desktop()
        if cycle == 1:
            guest("logout")
            print("Requested GNOME logout without restarting RustDesk")
    print("PASS: two native GDM logins and two GNOME input checks across logout")


if __name__ == "__main__":
    main()
