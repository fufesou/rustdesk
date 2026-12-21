"""Verify native GDM login, GNOME Wayland text entry and reconnect after logout."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from capture import verify_capture
from wayland_consent import qmp, virtual_console
from controller import HOST, LEFT_DOWN, LEFT_UP, MOUSE_MOVE, PORT, Session, decode_frame, proto

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
TEXT = "-/yz@"
BLACK_LIMIT = 32
GREETER_TIMEOUT = 75
SUFFIX = "äöüß"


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


def center_range(pixels, width, height):
    left, right = width * 3 // 10, width * 7 // 10
    center = b"".join(pixels[(y * width + left) * 3:(y * width + right) * 3]
                      for y in range(height // 4, height * 3 // 4))
    return min(center), max(center)


def local_console():
    with tempfile.TemporaryDirectory(dir=GUEST) as folder:
        image = Path(folder) / "greeter.ppm"
        with virtual_console(GUEST / "monitor") as console:
            qmp(console, "screendump", filename=str(image))
        magic, size, depth, pixels = image.read_bytes().split(b"\n", 3)
        assert magic == b"P6" and depth == b"255"
        width, height = map(int, size.split())
        assert len(pixels) == width * height * 3
        return center_range(pixels, width, height)


def display_status():
    command = """set -eu
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    vt=$(loginctl show-session "$sid" -p VTNr --value)
    if [[ $(cat /sys/class/tty/tty0/active) == tty$vt ]]; then echo "GDM active VT matches"; else echo "GDM active VT differs"; fi
    for output in /sys/class/drm/card*-*/dpms; do
        [[ -r $output ]] && echo "GDM DPMS: $(cat "$output")"
    done
    loginctl show-session "$sid" -p Type -p Class -p State -p Active -p LockedHint
    """
    subprocess.run(SSH + [command], check=True, timeout=10)


def check_local_greeter():
    start = time.monotonic()
    while True:
        local = local_console()
        elapsed = round(time.monotonic() - start, 1)
        print(f"GDM center before connection at {elapsed}s: console={local}")
        if local[1] >= BLACK_LIMIT:
            return
        if elapsed >= GREETER_TIMEOUT:
            display_status()
            raise TimeoutError("GDM console stayed black before a RustDesk connection")
        time.sleep(2)


def inspect_prompt(session, display, stage):
    """Allowlisted UI labels only, before the disposable password is entered."""
    labels = ("username", "user name", "password", "sign in", "next", "cancel", "not listed",
              "rdtester", "rustdesk", "connection", "settings", "welcome", "unlock", "remote")

    start = time.monotonic()
    waiting = False

    def inspect(message):
        nonlocal waiting
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if frame.key:
                pixels = decode_frame(frame.data, display, "scale=1600:1200")
                remote = center_range(pixels, 1600, 1200)
                local = local_console()
                elapsed = round(time.monotonic() - start, 1)
                print(f"GDM center {stage} at {elapsed}s: remote={remote} console={local}")
                if remote[1] < BLACK_LIMIT or local[1] < BLACK_LIMIT:
                    if not waiting:
                        display_status()
                        waiting = True
                    time.sleep(1)
                    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
                    continue
                if waiting:
                    print("GDM display became visible without input")
                image = b"P6\n1600 1200\n255\n" + pixels
                ocr = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11"],
                                     input=image, check=True, capture_output=True, timeout=10)
                seen = [name for name in labels if name.encode() in ocr.stdout.lower()]
                print(f"UI labels {stage}: {seen}")
                return True
        return False

    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
    session.wait_for("visible local and remote GDM prompt", inspect)


def check_marker(session, display, changed):
    # The connection manager can cover the center. Require a large area of the GTK window.
    def matches(message):
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if frame.key:
                pixels = decode_frame(frame.data, display, "scale=32:24:flags=area")
                colors = list(zip(pixels[0::3], pixels[1::3], pixels[2::3]))
                green = sum(g > 140 and max(r, b) < 85 for r, g, b in colors)
                purple = sum(min(r, b) > 140 and g < 85 for r, g, b in colors)
                if (purple if changed else green) > len(colors) // 3:
                    return True
                time.sleep(0.6)
                session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        return False

    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
    session.wait_for("exact GTK text" if changed else "empty GTK focus", matches)


def observe(stage):
    command = ('user=$(loginctl show-session "$(loginctl show-seat seat0 -p ActiveSession --value)" -p Name --value); '
               f'sudo -u "$user" python3 - {stage} "$(cat "$HOME/listener")"')
    probe = Path(__file__).with_name("gdm_probe.py").read_bytes()
    result = subprocess.run(SSH + [command], input=probe, timeout=25)
    if result.returncode:
        print(f"GDM inspection unavailable at {stage}, exit {result.returncode}")


def greeter_text(session, text):
    if os.environ["MODE"] != "local":
        type_text(session, text)
        return
    # Positions of the four dedicated German keys on the emulated keyboard.
    keys = {"ä": "apostrophe", "ö": "semicolon", "ü": "bracket_left", "ß": "minus"}
    with virtual_console(GUEST / "monitor") as stream:
        for char in text:
            key = {"type": "qcode", "data": keys.get(char, char)}
            qmp(stream, "send-key", keys=[key], **{"hold-time": 65})
            time.sleep(0.15)


def login(password, sample):
    guest("greeter")
    check_local_greeter()
    with socket.socket() as sock:
        session, display = connect(sock)
        time.sleep(4)
        inspect_prompt(session, display, "before username")
        observe("start")
        if sample:
            greeter_text(session, SUFFIX)
            time.sleep(0.9)
            observe("sample")
            for _ in SUFFIX:
                session.press_key(proto.Backspace)
                time.sleep(0.14)
        type_text(session, "rdtester")
        session.press_key(proto.Return)
        time.sleep(3)
        inspect_prompt(session, display, "after username")
        observe("ready")
        greeter_text(session, password)
        session.press_key(proto.Return)
        print("Submitted a disposable account through the native GDM prompt")
        time.sleep(2)
    guest("user")
    print("PASS: GDM accepted the test login and opened GNOME Wayland")


def check_desktop():
    with socket.socket() as sock:
        session, display = connect(sock)
        session.press_key(proto.Escape)
        time.sleep(1)
        guest("target")
        for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
            click = proto.MouseEvent(mask=mask, x=display.x + display.width // 5, y=display.y + 18)
            session.send(proto.Message(mouse_event=click))
            time.sleep(0.2)
        check_marker(session, display, False)
        print("PASS: focused empty GTK entry on GNOME Wayland")
        type_text(session, TEXT)
        time.sleep(0.6)
        check_marker(session, display, True)
        guest("matched")
        print("PASS: GNOME Wayland received the exact Legacy text -/yz@")
        session.disconnect()


def set_password(sensitive):
    password = secrets.token_hex(10) + (SUFFIX if sensitive else "")
    if os.environ["LOGIN"] == "mixed":
        password = "ÄÖÜäöüß-/yz@" + password
    subprocess.run(SSH + ["sudo chpasswd"], input=f"rdtester:{password}\n",
                   text=True, check=True, timeout=15)
    return password


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    scenario = os.environ["LOGIN"]
    print(f"GDM scenario: {scenario}")
    sensitive = scenario == "native"
    password = set_password(sensitive)
    cycles = int(os.environ["CYCLES"])
    for cycle in range(1, cycles + 1):
        print(f"GDM login and desktop check {cycle}/{cycles}")
        login(password, sensitive)
        check_desktop()
        if cycle < cycles:
            if cycle == 1 and scenario == "after-logout":
                print("GDM scenario: switch to native German characters before logout")
                sensitive = True
                password = set_password(sensitive)
            guest("logout")
            print("Requested GNOME logout without restarting RustDesk")
    print(f"PASS: {cycles} native GDM logins and GNOME input checks across logout")


if __name__ == "__main__":
    main()
