"""Authenticate on stock Fedora Plasma Login and check each Plasma logout."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from capture import verify_capture
from controller import HOST, PORT, Session, decode_frame, proto, LEFT_DOWN, LEFT_UP, MOUSE_MOVE

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
PUNCTUATION = "-/yz@"
NATIVE = "äöüß"


def guest(phase):
    layout = os.environ["LAYOUT"]
    assert layout in ("de", "us")
    subprocess.run(SSH + ["bash fixture/guest_desktop.sh", layout, phase],
                   check=True, timeout=245)


def legacy_text(session, text):
    for char in text:
        event = proto.KeyEvent(press=True, chr=ord(char), mode=proto.Legacy)
        session.send(proto.Message(key_event=event))
        time.sleep(0.15)


def form_frame(session):
    def keyframe(message):
        return message.HasField("video_frame") and any(f.key for f in message.video_frame.vp8s.frames)

    for _ in range(3):
        time.sleep(0.5)
        session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        message = session.wait_for("Plasma Login keyframe", keyframe)
    return next(f.data for f in message.video_frame.vp8s.frames if f.key)


def confirm_account(frame, display):
    for transform in ("scale=1600:1000", "crop=iw*0.5:ih*0.6,scale=1600:1000,negate"):
        pixels = decode_frame(frame, display, transform)
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", "11"], check=True, timeout=12,
            input=b"P6\n1600 1000\n255\n" + pixels, capture_output=True,
        )
        if b"cloudtester" in b"".join(result.stdout.lower().split()):
            print("PASS: the selected disposable Plasma Login account is visible")
            return
    raise RuntimeError("Plasma Login did not display the disposable account")


def reveal_prompt(session, display):
    # A focused field does not always show its placeholder. Verify an edit and its removal.
    for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
        event = proto.MouseEvent(mask=mask, x=display.x + 75, y=display.y + display.height // 3)
        session.send(proto.Message(mouse_event=event))
        time.sleep(0.22)
    session.press_key(proto.Backspace)
    frame = form_frame(session)
    confirm_account(frame, display)
    crop = "crop=iw*0.5:ih*0.42:iw*0.25:ih*0.35,scale=640:360"
    before = decode_frame(frame, display, crop)
    sample = "aaaaaaaaaa"
    legacy_text(session, sample)
    filled = decode_frame(form_frame(session), display, crop)
    for _ in sample:
        session.press_key(proto.Backspace)
        time.sleep(0.12)
    cleared = decode_frame(form_frame(session), display, crop)
    # Count pixels that changed and returned to the original value. Ignore VP8 noise.
    edited = sum(abs(x - y) > 48 and abs(y - z) > 48 and abs(x - z) < 24
                 for x, y, z in zip(before[1::3], filled[1::3], cleared[1::3]))
    print(f"Plasma Login field pixels changed and restored: {edited}")
    if edited < 90:
        raise RuntimeError("Missing visible edit and clear at the selected account")


def submit(password):
    with socket.create_connection((HOST, PORT), timeout=20) as sock:
        session = Session(sock)
        display = session.login()
        session.wait_for("first video frame", lambda message: message.HasField("video_frame"))
        verify_capture(GUEST / "monitor", "drm")
        time.sleep(4)
        reveal_prompt(session, display)
        legacy_text(session, password)
        session.press_key(proto.Return)
        print("Submitted the disposable account through RustDesk Legacy")
        time.sleep(2)


def main():
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    scenarios = [("punctuation", PUNCTUATION)]
    if os.environ["LAYOUT"] == "de":
        scenarios += [("native", NATIVE), ("mixed", "ÄÖÜ" + NATIVE + PUNCTUATION)]
    else:
        scenarios *= 3
    guest("greeter")
    for cycle, (label, sample) in enumerate(scenarios, start=1):
        print(f"Plasma Login cycle {cycle}: {label}")
        password = secrets.token_hex(12) + sample
        subprocess.run(SSH + ["sudo chpasswd"], input=f"plasma:{password}\n",
                       text=True, check=True, timeout=15)
        submit(password)
        guest("desktop")
        time.sleep(5)
        guest("logout")
        guest("greeter")
    print(f"PASS: {len(scenarios)} Plasma Login authentications and Plasma logout cycles")


if __name__ == "__main__":
    main()
