"""Verify native GDM login, GNOME Wayland text entry and reconnect after logout."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from capture import verify_capture
from controller import HOST, PORT, Session, proto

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


def login(password):
    guest("greeter")
    with socket.socket() as sock:
        session, _ = connect(sock)
        time.sleep(1)
        type_text(session, "rdtester")
        session.press_key(proto.Return)
        time.sleep(2)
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
    password = secrets.token_hex(10) + TEXT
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
