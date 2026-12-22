"""Exercise audio on the unmodified Android app against an isolated Linux host."""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import time
import xml.etree.ElementTree as ET

import markers
import peers


TEMP = Path(os.environ["RUNNER_TEMP"])
APP = "com.carriez.flutter_hbb"
ACTIVITY = f"{APP}/.MainActivity"
UI = "/data/local/tmp/rd534.xml"
PORT = "tcp:21118"
WAIT = 60
INSTALL_TIMEOUT = 120
POLL = 0.35
STALL_MS = 300
CANDIDATE_PAUSES = 3
MONITOR_LATENCY_MS = 120
SCREEN_SIZE = "720x1280"
SCREEN_DENSITY = "240"


def operation(args):
    if args[0] != "shell":
        return args[0]
    if args[1] == "su":
        return f"shell su {args[3]}"
    if args[1] in ("am", "input"):
        return f"shell {args[1]} {args[2]}"
    return "shell uiautomator" if "uiautomator" in args[1] else f"shell {args[1]}"


def adb(*args, timeout=WAIT):
    try:
        result = subprocess.run(["adb", *args], capture_output=True, text=True,
                                errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"adb {operation(args)} timed out") from None
    if result.returncode:
        # adb errors can echo a connection URI containing the temporary password.
        reasons = ("Permission denied", "No such file or directory", "No such process",
                   "device offline", "no devices/emulators found", "SecurityException")
        detail = next((f" ({reason})" for reason in reasons if reason in result.stderr), "")
        raise RuntimeError(f"adb {operation(args)} failed with exit code {result.returncode}{detail}")
    return result.stdout.strip()


def shell(*args):
    return adb("shell", *args)


def write_options(name, options):
    root = f"/data/user/0/{APP}"
    config = f"{root}/app_flutter"
    uid = int(shell("su", "0", "stat", "-c", "%u", root))
    fixture = TEMP / name
    fixture.write_text("[options]\n" + options)
    staged = f"/data/local/tmp/rd534-{name}"
    adb("push", str(fixture), staged)
    shell("su", "0", "mkdir", "-p", config)
    shell("su", "0", "cp", staged, f"{config}/{fixture.name}")
    shell("su", "0", "chown", "-R", f"{uid}:{uid}", config)
    shell("su", "0", "restorecon", "-R", config)


def install(*, host=False):
    adb("wait-for-device")
    apk = TEMP / "rustdesk.apk"
    adb("install", "--no-incremental", "-g", str(apk), timeout=INSTALL_TIMEOUT)
    options = "custom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n"
    if host:
        options += "direct-server = 'Y'\napprove-mode = 'click'\n"
        write_options("RustDesk_local.toml", "show-scam-warning = 'N'\ndisable-floating-window = 'Y'\n")
    write_options("RustDesk2.toml", options)
    shell("wm", "size", SCREEN_SIZE)
    shell("wm", "density", SCREEN_DENSITY)
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    # A cold-boot launcher ANR can cover the app on the Google APIs image.
    shell("am", "force-stop", "com.google.android.apps.nexuslauncher")
    adb("forward" if host else "reverse", PORT, PORT)


def media_volume():
    response = shell("cmd", "media_session", "volume", "--get")
    match = re.search(r"volume is (\d+) in range \[\d+\.\.(\d+)\]", response)
    if not match:
        raise RuntimeError("Cannot read Android's media volume")
    return tuple(map(int, match.groups()))


def check_playback(label):
    # Android keeps a separate volume for the output selected by REMOTE_SUBMIX.
    initial, maximum = media_volume()
    current = initial
    deadline = time.monotonic() + WAIT
    while current < maximum and time.monotonic() < deadline:
        shell("input", "keyevent", "KEYCODE_VOLUME_UP")
        time.sleep(POLL)
        current, _ = media_volume()
    print(f"Android media volume {initial} -> {current}/{maximum}", flush=True)
    if current != maximum:
        raise RuntimeError("Android did not apply the requested media volume")
    peers.measure(label, True)


@contextmanager
def output_monitor():
    # Capture the Android output mix before QEMU's host-side sound driver.
    version = os.environ["SCRCPY_VERSION"]
    jar = "/data/local/tmp/rd534-audio.jar"
    adb("push", str(TEMP / f"scrcpy-server-v{version}"), jar)
    capture = ["adb", "shell", f"CLASSPATH={jar}", "app_process", "/",
               "com.genymobile.scrcpy.Server", version, "log_level=error", "control=false",
               "video=false", "audio_source=output", "audio_codec=raw", "raw_stream=true",
               "cleanup=false"]
    play = ["pacat", "--playback", "--device=rd534", "--raw", "--format=s16le",
            "--channels=2", f"--rate={peers.RATE}", f"--latency-msec={MONITOR_LATENCY_MS}"]
    with ExitStack() as resources:
        listener = resources.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(WAIT)
        adb("reverse", "localabstract:scrcpy", f"tcp:{listener.getsockname()[1]}")
        source = resources.enter_context(peers.running(capture, stdin=subprocess.DEVNULL))
        stream, _ = listener.accept()
        resources.enter_context(stream)
        sink = resources.enter_context(peers.running(play, stdin=stream))
        yield
        if source.poll() is not None or sink.poll() is not None:
            raise RuntimeError("The Android output monitor stopped during the session")


def screen():
    result = shell(f": > {UI} && uiautomator dump {UI}")
    if not result.endswith(f"dumped to: {UI}"):
        return {}
    root = ET.fromstring(adb("exec-out", "cat", UI))
    return {label.casefold(): node for node in root.iter("node")
            for label in (node.get("text", "") + "\n" + node.get("content-desc", "")).splitlines()}


def open_app():
    shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-n", ACTIVITY)
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        tab = screen().get("connection")
        if tab is not None and tab.get("package") == APP:
            return
        time.sleep(POLL)
    raise TimeoutError("RustDesk did not show the Connection page")


def connect(password):
    open_app()
    uri = f"rustdesk://connection/new/127.0.0.1?password={password}"
    shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", uri, "-n", ACTIVITY)
    check_playback("Android playback")
    if not peers.connected():
        raise AssertionError("Android did not open a direct connection")


def disconnect():
    shell("am", "force-stop", APP)
    peers.measure("Android disconnected", False)
    deadline = time.monotonic() + WAIT
    while peers.connected():
        if time.monotonic() > deadline:
            raise TimeoutError("Android session remained connected")
        time.sleep(POLL)


def app_pid():
    return str(int(shell("pidof", APP)))


def pause():
    pid = app_pid()
    shell("su", "0", "kill", "-STOP", pid)
    try:
        time.sleep(STALL_MS / markers.SECOND_MS)
    finally:
        shell("su", "0", "kill", "-CONT", pid)
    if app_pid() != pid or not peers.connected():
        raise AssertionError("Process or connection changed during playback pause")


def verify_recoveries(role):
    for _ in range(CANDIDATE_PAUSES if role in ("candidate", "voice") else 1):
        markers.verify_recovery(pause, baseline=role == "master")


def diagnostics():
    log = shell("logcat", "-d", "-t", "2000")
    flags = ("recved audio format", "Failed to start audio playback", "AudioTrack",
             "AAudioStream", "AudioFlinger", "FATAL EXCEPTION")
    print("Android audio log counts", {flag: log.count(flag) for flag in flags})
    nodes = screen()
    labels = ("connection", "share screen", "start service", "stop service", "voice call",
              "accept", "disconnect", "wait", "close app", "ok", "skip", "allow")
    print("Visible controls", [label for label in labels if label in nodes])
    peers.desktop_status()


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Use the workflow's temporary emulator")
    os.umask(0o077)
    install()
    password = secrets.token_hex(16)
    with output_monitor(), peers.host_session(os.environ["HOST_VERSION"], password, markers=True):
        try:
            connect(password)
            pid = app_pid()
            verify_recoveries(os.environ["RECEIVER"])
            peers.measure("Android after pause", True)
            if app_pid() != pid or not peers.connected():
                raise AssertionError("The session restarted during recovery")
            disconnect()
            connect(password)
            disconnect()
        except Exception:
            diagnostics()
            raise


if __name__ == "__main__":
    main()
