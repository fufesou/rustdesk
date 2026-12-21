"""Use the packaged Breeze theme to authenticate a disposable user through SDDM."""
import os
from pathlib import Path
import secrets
import socket
import statistics
import subprocess
import tempfile
import time

from capture import verify_capture
from controller import HOST, LEFT_DOWN, LEFT_UP, MOUSE_MOVE, PORT, Session, decode_frame, proto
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


def local_key(stream, *names):
    keys = [{"type": "qcode", "data": name} for name in names]
    qmp(stream, "send-key", keys=keys, **{"hold-time": 65})
    time.sleep(0.16)


def local_text(password):
    assert os.environ["LAYOUT"] == "de" and password.endswith("-/yz@")
    with virtual_console(GUEST / "monitor") as stream:
        local_key(stream, "shift")
        time.sleep(1)
        for key in password[:-5]:
            local_key(stream, key)
        for chord in (("slash",), ("shift", "7"), ("z",), ("y",), ("alt_r", "q")):
            local_key(stream, *chord)


def legacy_text(session, text):
    for char in text:
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.15)


def greeter_pixels(stream, display):
    # Only called before entering the credential. No frame leaves the runner.
    time.sleep(0.65)
    with tempfile.TemporaryDirectory(dir=GUEST) as folder:
        image = Path(folder) / "preflight.ppm"
        qmp(stream, "screendump", filename=str(image))
        magic, size, _, data = image.read_bytes().split(b"\n", 3)
    assert magic == b"P6" and list(map(int, size.split())) == [display.width, display.height]
    return data


def changed_rows(before, after, display):
    width, height = display.width, display.height
    return [y for y in range(height // 3, height * 4 // 5)
            for x in range(width // 4, width * 3 // 4)
            if abs(before[(y * width + x) * 3 + 1] - after[(y * width + x) * 3 + 1]) > 60]


def focus(session, display):
    marker = "abc123"
    with virtual_console(GUEST / "monitor") as stream:
        local_key(stream, "shift")
        time.sleep(1.5)
        initial = greeter_pixels(stream, display)
        for key in marker:
            local_key(stream, key)
        typed = greeter_pixels(stream, display)
        for _ in marker:
            local_key(stream, "backspace")
        empty = greeter_pixels(stream, display)
        appeared = changed_rows(initial, typed, display)
        cleared = changed_rows(empty, typed, display)
        print("SDDM preflight: local public marker changes", len(appeared), len(cleared))
        assert len(appeared) > 45 and len(cleared) > 45, "No visible input field change"
        row = int(statistics.median(cleared))
        assert abs(row - statistics.median(appeared)) < 12, "Ambiguous field position"
        for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
            click = proto.MouseEvent(mask=mask, x=display.x + display.width // 2, y=display.y + row)
            session.send(proto.Message(mouse_event=click))
            time.sleep(0.18)
        legacy_text(session, marker)
        remote = greeter_pixels(stream, display)
        for _ in marker:
            session.press_key(proto.Backspace)
            time.sleep(0.16)
        after = greeter_pixels(stream, display)
        print("SDDM preflight: remote public marker changes", len(changed_rows(empty, remote, display)),
              len(changed_rows(after, remote, display)))
        print("SDDM preflight: local vs remote differences before and after clear",
              len(changed_rows(typed, remote, display)), len(changed_rows(empty, after, display)))


def login_input(session, display, password):
    mode = os.environ["MODE"]
    if mode in ("master", "candidate"):
        focus(session, display)
    if mode in ("connected-local", "remote-return"):
        local_text(password)
    else:
        legacy_text(session, password)
    if mode in ("connected-local", "local-return"):
        with virtual_console(GUEST / "monitor") as stream:
            local_key(stream, "ret")
    else:
        session.press_key(proto.Return)
    print("Submitted the disposable account with input mode", mode)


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
        time.sleep(2)
        login_input(session, display, password)
        time.sleep(2)


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    password = secrets.token_hex(10) + "-/yz@"
    subprocess.run(SSH + ["sudo chpasswd"], input=f"plasma:{password}\n",
                   text=True, check=True, timeout=15)
    guest("greeter")
    cycles = CYCLES if os.environ["MODE"] in ("master", "candidate") else 1
    for cycle in range(1, cycles + 1):
        print(f"SDDM login and logout {cycle}/{cycles}")
        submit(password)
        guest("desktop")
        time.sleep(5)
        guest("logout")
        guest("greeter")
    print(f"PASS: {cycles} Breeze logins, Plasma logouts and returns to SDDM")


if __name__ == "__main__":
    main()
