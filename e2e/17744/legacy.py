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


def reveal_prompt(session, display):
    # Plasma Login hides the form ten seconds after activity. Click away from all controls.
    for mask in (MOUSE_MOVE, LEFT_DOWN, LEFT_UP):
        event = proto.MouseEvent(mask=mask, x=display.x + 75, y=display.y + display.height // 3)
        session.send(proto.Message(mouse_event=event))
        time.sleep(0.22)
    session.press_key(proto.Backspace)

    def keyframe(message):
        return message.HasField("video_frame") and any(f.key for f in message.video_frame.vp8s.frames)
    for _ in range(4):
        time.sleep(0.55)
        session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        message = session.wait_for("Plasma Login keyframe", keyframe)
    frame = next(f for f in message.video_frame.vp8s.frames if f.key)
    selected = prompt = False
    for transform, mode in (
        ("scale=1600:1000", "11"),
        ("crop=iw*0.5:ih*0.6,scale=1600:1000,negate", "11"),
        ("crop=iw*0.4:ih*0.55,scale=1600:1000,format=gray,lut=y='if(gt(val,180),0,255)'", "11"),
        ("crop=iw*0.4:ih*0.55,scale=1600:1000,format=gray,lut=y='if(gt(val,110),255,0)'", "6"),
        ("crop=iw*0.4:ih*0.45:iw*0.3:ih*0.38,scale=1600:1000,format=gray,negate", "11"),
    ):
        pixels = decode_frame(frame.data, display, transform)
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", mode], check=True, timeout=12,
            input=b"P6\n1600 1000\n255\n" + pixels, capture_output=True,
        )
        text = b"".join(result.stdout.lower().split())
        selected |= b"cloudtester" in text
        prompt |= any(word in text for word in (b"password", b"passwort", b"kennwort"))
        print(f"Plasma Login account visible={selected}, password field={prompt}")
        print("Plasma Login form controls", [w for w in ("username", "switchuser", "login", "sleep", "restart") if w.encode() in text])
        if selected and prompt:
            return
    raise RuntimeError("Plasma Login did not display the disposable account or password prompt")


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
