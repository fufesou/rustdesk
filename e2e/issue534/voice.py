"""Send a real voice call from a Linux controller to a controlled Android device."""

import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time

import markers
import peers


SHORTCUT = "ctrl+alt+shift+s"
CALLER = "--caller"
POLL_SECONDS = 0.35
UI_TIMEOUT = 60
AUDIO_PERIODS = 120
PLAYBACK_SINK = "rd534_incoming"


def wait_for_command(expected, *, timeout=UI_TIMEOUT):
    if not select.select([sys.stdin], [], [], timeout)[0]:
        raise TimeoutError(f"Timed out waiting for {expected}")
    if sys.stdin.readline().strip() != expected:
        raise RuntimeError(f"Expected {expected} from the Android test")


def shortcut():
    window = peers.session_window()
    peers.command("xdotool", "windowactivate", "--sync", window)
    peers.command("xdotool", "mousemove", "--window", window, "250", "240")
    peers.command("xdotool", "key", "--delay", "80", SHORTCUT)


def start_call():
    deadline = time.monotonic() + UI_TIMEOUT
    logs = Path.home() / ".local/share/logs/RustDesk"
    while time.monotonic() < deadline:
        if any("handle_peer_info :" in log.read_text(errors="replace") for log in logs.rglob("*.log")):
            shortcut()
            return
        time.sleep(POLL_SECONDS)
    raise TimeoutError("The controller never received the host's peer info")


def microphone():
    # Keep incoming audio out of the monitor used as the Linux microphone.
    peers.command("pactl", "load-module", "module-null-sink", f"sink_name={PLAYBACK_SINK}")
    peers.command("pactl", "set-default-sink", PLAYBACK_SINK)
    peers.command("pactl", "set-default-source", "rd534.monitor")
    source = Path.home() / "voice.raw"
    block = markers.marked_tone()
    with source.open("wb") as audio:
        for _ in range(AUDIO_PERIODS):
            block.tofile(audio)
    return ["paplay", "--device=rd534", "--raw", "--format=s16le", "--channels=1",
            f"--rate={peers.RATE}", str(source)]


def caller():
    peers.audio_desktop("toggle_voice_call")
    peers.configure(False)
    peers.verify_login()
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    with peers.running(["openbox"], **quiet), peers.running(microphone(), **quiet):
        peers.measure("isolated Linux microphone", True)
        with peers.running([peers.binary("source"), "--connect", peers.TARGET], **quiet):
            try:
                wait_for_command("call")
                start_call()
                wait_for_command("hangup", timeout=UI_TIMEOUT + peers.TIMEOUT)
                shortcut()
                wait_for_command("exit")
            except Exception:
                peers.desktop_status()
                raise


def find_control(*labels, title=None):
    deadline = time.monotonic() + UI_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        nodes = android.screen()
        if title is not None and title not in nodes:
            continue
        for label in labels:
            if label in nodes:
                return label, nodes[label]
    raise TimeoutError(f"Missing Android control {labels} on {title}")


def tap(label, node):
    if node.get("package") not in (android.APP, "com.android.systemui"):
        raise RuntimeError(f"Unexpected app for {label}")
    left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
    print(f"Tapping {label}", flush=True)
    android.shell("input", "tap", str((left + right) // 2), str((top + bottom) // 2))


def share():
    android.open_app()
    tap(*find_control("share screen"))
    tap(*find_control("start service"))
    deadline = time.monotonic() + UI_TIMEOUT
    while time.monotonic() < deadline:
        label, node = find_control("choose folder", "skip", "ok", "a single app",
                                   "start now", "start recording")
        if label == "choose folder":
            android.shell("input", "keyevent", "KEYCODE_BACK")
            continue
        tap(label, node)
        if label == "a single app":
            tap(*find_control("entire screen"))
        if label in ("start now", "start recording"):
            find_control("stop service", "your device")
            return
    raise TimeoutError("Screen sharing did not start on the emulator")


def send(client, action):
    client.stdin.write(action + "\n")
    client.stdin.flush()


def exercise(client):
    tap(*find_control("accept"))
    find_control("disconnect")
    send(client, "call")
    tap(*find_control("accept", title="voice call"))
    android.check_playback("Android playing the incoming voice call")
    pid = android.app_pid()
    android.verify_recoveries("voice")
    peers.measure("Voice audio after the pause", True)
    if android.app_pid() != pid or not peers.connected():
        raise AssertionError("The session restarted during voice recovery")
    send(client, "hangup")
    peers.measure("Voice call ended", False)
    if not peers.connected():
        raise AssertionError("Ending the voice call closed the screen session")
    send(client, "exit")
    if client.wait(timeout=UI_TIMEOUT):
        raise RuntimeError("The Linux caller failed")


def incoming():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ["RECEIVER"] != "voice":
        raise RuntimeError("Use the voice job's temporary emulator")
    android.install(host=True)
    with android.output_monitor():
        receive_call()


def receive_call():
    try:
        share()
        peers.measure("Android before the call", False)
        with peers.running(peers.login_command(__file__, CALLER), stdin=subprocess.PIPE,
                           text=True, cwd=peers.BUNDLE) as client:
            exercise(client)
        android.disconnect()
    except Exception:
        android.diagnostics()
        raise


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == [CALLER]:
        caller()
    else:
        import android
        incoming()
