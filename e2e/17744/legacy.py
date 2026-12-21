"""Use the packaged Breeze theme to authenticate a disposable user through SDDM."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from capture import verify_capture
from wayland_consent import qmp, virtual_console
from controller import HOST, PORT, Session, decode_frame, proto

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
CYCLES = 2
NATIVE = "äöüß"
MIXED = "ÄÖÜäöüß-/yz@"
MODE = os.environ["MODE"]


def guest(phase):
    layout = os.environ["LAYOUT"]
    assert layout in ("de", "us")
    subprocess.run(SSH + ["bash /mnt/pr118/guest_desktop.sh legacy wayland", layout, phase],
                   check=True, timeout=245)


def legacy_text(session, text):
    for char in text:
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.15)


def local_submit(password):
    assert os.environ["LAYOUT"] == "de"
    keys = {"ä": "apostrophe", "ö": "semicolon", "ü": "bracket_left", "ß": "minus",
            "-": "slash", "/": "shift 7", "y": "z", "z": "y", "@": "alt_r q"}
    with virtual_console(GUEST / "monitor") as stream:
        for char in [*password, "ret"]:
            positions = keys.get(char.lower(), char).split()
            if char.isupper():
                positions.insert(0, "shift")
            chord = [{"type": "qcode", "data": pos} for pos in positions]
            qmp(stream, "send-key", keys=chord, **{"hold-time": 65})
            time.sleep(0.16)
    print("Submitted the disposable account with the local German keyboard")


def submit(password):
    with socket.create_connection((HOST, PORT), timeout=20) as sock:
        session = Session(sock)
        display = session.login()

        def visible(message):
            if not message.HasField("video_frame"):
                return False
            for frame in message.video_frame.vp8s.frames:
                if frame.key:
                    pixels = decode_frame(frame.data, display, "scale=80:60:flags=area")
                    if max(pixels) - min(pixels) > 55:
                        return True
                    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
            return False

        session.wait_for("visible SDDM greeter", visible)
        verify_capture(GUEST / "monitor", "drm")
        time.sleep(3.15)
        if MODE.startswith("local-"):
            local_submit(password)
        else:
            legacy_text(session, password)
            session.press_key(proto.Return)
            print("Submitted the disposable account through RustDesk Legacy")
        time.sleep(2)


def set_password(suffix):
    password = secrets.token_hex(10) + suffix
    if MODE in ("mixed", "local-mixed"):
        password = MIXED + password
    if MODE == "mixed-tail":
        password += MIXED
    subprocess.run(SSH + ["sudo chpasswd"], input=f"plasma:{password}\n",
                   text=True, check=True, timeout=15)
    return password


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    guest("greeter")
    guest("fresh")
    switch = MODE.endswith("after-logout")
    password = set_password("-/yz@" if switch else "")
    for cycle in range(1, CYCLES + 1):
        print(f"SDDM login and logout {cycle}/{CYCLES}")
        submit(password)
        guest("desktop")
        if switch and cycle == 1:
            print("SDDM switching to native German characters before logout")
            password = set_password(NATIVE)
        time.sleep(5)
        guest("logout")
        guest("greeter")
    print(f"PASS: {CYCLES} Breeze logins, Plasma logouts and returns to SDDM")


if __name__ == "__main__":
    main()
