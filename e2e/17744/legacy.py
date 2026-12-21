"""Use the packaged Breeze theme to authenticate a disposable user through SDDM."""
import csv
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from capture import verify_capture
from controller import HOST, MOUSE_MOVE, PORT, Session, decode_frame, proto
from wayland_consent import qmp, virtual_console

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
CYCLES = 3


def guest(phase):
    layout = os.environ["LAYOUT"]
    assert layout in ("de", "us")
    subprocess.run(SSH + ["bash /mnt/pr118/guest_desktop.sh legacy wayland", layout, phase],
                   check=True, timeout=245)


def inspect_empty_greeter():
    # Record only allowlisted labels before typing any test data.
    with tempfile.TemporaryDirectory(dir=GUEST) as folder:
        image = Path(folder) / "empty.ppm"
        with virtual_console(GUEST / "monitor") as stream:
            qmp(stream, "screendump", filename=str(image))
        ocr = subprocess.run(["tesseract", str(image), "stdout", "--psm", "11", "tsv"],
                             capture_output=True, text=True, timeout=12, check=True)
        labels = {row["text"].casefold().strip(".,:") for row in
                  csv.DictReader(ocr.stdout.splitlines(), delimiter="\t")}
        print("SDDM visible labels:", sorted(labels & {"plasma", "username", "password", "session"}))


def local_submit(password):
    assert os.environ["LAYOUT"] == "de" and password.endswith("-/yz@")
    with virtual_console(GUEST / "monitor") as stream:
        def send(*names):
            keys = [{"type": "qcode", "data": name} for name in names]
            qmp(stream, "send-key", keys=keys, **{"hold-time": 65})
            time.sleep(0.17)

        send("shift")
        time.sleep(1)
        for key in password[:-5]:
            send(key)
        for chord in (("slash",), ("shift", "7"), ("z",), ("y",), ("alt_r", "q"), ("ret",)):
            send(*chord)
    print("Submitted the same login format with the local German keyboard")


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
        motion = proto.MouseEvent(mask=MOUSE_MOVE, x=display.x + 30, y=display.y + 30)
        session.send(proto.Message(mouse_event=motion))
        session.press_key(proto.Shift)
        time.sleep(1.5)
        inspect_empty_greeter()
        for char in password:
            event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
            session.send(proto.Message(key_event=event))
            time.sleep(0.15)
        session.press_key(proto.Return)
        print("Submitted the disposable account via Legacy")
        time.sleep(2)


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    mode = os.environ["MODE"]
    password = secrets.token_hex(10) + ("" if mode == "hex" else "-/yz@")
    subprocess.run(SSH + ["sudo chpasswd"], input=f"plasma:{password}\n",
                   text=True, check=True, timeout=15)
    guest("greeter")
    for cycle in range(1, CYCLES + 1):
        print(f"SDDM login and logout {cycle}/{CYCLES}")
        if mode == "local":
            local_submit(password)
        else:
            submit(password)
        guest("desktop")
        time.sleep(5)
        guest("logout")
        guest("greeter")
    print(f"PASS: {CYCLES} Breeze logins, Plasma logouts and returns to SDDM")


if __name__ == "__main__":
    main()
