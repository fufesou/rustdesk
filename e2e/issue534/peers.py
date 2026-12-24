"""Check actual RustDesk audio between two isolated desktops on a hosted runner."""

from array import array
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import secrets
import select
import subprocess
import sys
import time


BUNDLE = Path(__file__).resolve().parent
TARGET = "127.0.0.1:21118"
RATE = 48_000
FREQUENCY = 997
SAMPLES = RATE // 10
TIMEOUT = 60
WINDOW_POLL_SECONDS = 0.2
SILENCE = 0.003
TONE = 0.03
CONSECUTIVE_WINDOWS = 6
INT16 = 32768
PHASE = math.tau * FREQUENCY / RATE
SINE = [math.sin(i * PHASE) for i in range(SAMPLES)]
COSINE = [math.cos(i * PHASE) for i in range(SAMPLES)]
CONFIG = Path.home() / ".config/rustdesk"
DISPLAY_ARGS = ["-s", "-screen 0 1280x800x24 -nolisten tcp"]
MUTE_SHORTCUT_VIEWERS = ("source", "1.5.5")


def command(*args):
    return subprocess.check_output(args, timeout=15, text=True).strip()


@contextmanager
def running(args, **kwargs):
    with subprocess.Popen(args, **kwargs) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    raise TimeoutError("Test process did not terminate") from None


def audio_desktop(action="toggle_mute"):
    runtime = Path.home() / ".rd534-runtime"
    if runtime != Path(os.environ["XDG_RUNTIME_DIR"]) or runtime.stat().st_uid != os.getuid():
        raise RuntimeError("Wrong runtime directory for this audio desktop")
    os.environ.update(PULSE_RUNTIME_PATH=str(runtime / "pulse"), XDG_SESSION_TYPE="x11",
                      RUSTDESK_FORCED_DISPLAY_SERVER="x11", GDK_BACKEND="x11",
                      NO_AT_BRIDGE="1", LIBGL_ALWAYS_SOFTWARE="1", PULSE_LATENCY_MSEC="60")
    command("pulseaudio", "-n", "--daemonize=yes", "--log-target=stderr", "--exit-idle-time=-1",
            "--load=module-native-protocol-unix",
            "--load=module-null-sink sink_name=rd534 rate=48000 channels=2")
    if "rd534.monitor" not in command("pactl", "list", "short", "sources"):
        raise RuntimeError("Missing isolated PulseAudio monitor")
    CONFIG.mkdir(parents=True, exist_ok=True)
    binding = {"action": action, "mods": ["primary", "alt", "shift"], "key": "s"}
    shortcuts = json.dumps({"enabled": True, "bindings": [binding]})
    (CONFIG / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n"
        f"keyboard-shortcuts = '{shortcuts}'\n"
        "[ui_flutter]\nremoteMenubarState = '{\"pin\":true}'\n"
    )


def configure(host):
    # 1.2.3 permits audio only when enable-audio is empty. Newer hosts also default to on.
    (CONFIG / "RustDesk2.toml").write_text(
        "[options]\ncustom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n"
        "approve-mode = 'password'\nverification-method = 'use-permanent-password'\n"
        f"direct-server = '{'Y' if host else 'N'}'\n"
    )


def binary(version):
    return (BUNDLE / version / "peer").resolve(strict=True)


def desktop_status():
    logs = Path.home() / ".local/share/logs/RustDesk"
    flags = ("handle_peer_info :", "pa monitor:", "recved audio format",
             "Failed to start audio playback", "Could not create simple pulse")
    counts = dict.fromkeys(flags, 0)
    for path in logs.rglob("*.log"):
        data = path.read_text(errors="replace")
        for flag in flags:
            counts[flag] += data.count(flag)
    streams = {kind: len(command("pactl", "list", "short", kind).splitlines())
               for kind in ("sink-inputs", "source-outputs")}
    print(f"Desktop status direct={connected()} {streams} {counts}", flush=True)


def verify_login():
    sessions = command("loginctl", "list-sessions", "--no-legend").splitlines()
    session, = [row.split()[0] for row in sessions if "rdhost" in row.split()]
    status = command("loginctl", "show-session", session, "-p", "State", "-p", "Type")
    if "Type=x11" not in status or "State=active" not in status:
        raise RuntimeError(f"Expected an active X11 login, got {status!r}")


def host(version):
    configure(True)
    verify_login()
    password = sys.stdin.readline().strip()
    if not password:
        raise ValueError("Missing temporary password")
    (CONFIG / "RustDesk.toml").write_text(f"password = '{password}'\n")
    if "--markers" in sys.argv[2:]:
        from markers import marked_tone
        block = marked_tone()
    else:
        block = array("h", (int(INT16 / 4 * math.sin(i * PHASE)) for i in range(RATE)))
    signal = Path.home() / "rd534.raw"
    with signal.open("wb") as data:
        for _ in range(4 * TIMEOUT):
            block.tofile(data)
    audio = ["paplay", "--raw", "--channels=1", "--format=s16le", "--rate=48000", str(signal)]
    with running(audio, stdin=subprocess.DEVNULL) as tone:
        measure("isolated host", True)
        with running([binary(version), "--server"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL) as server:
            monitor_host(tone, server)


def monitor_host(tone, server):
    while sys.stdin.read(1):
        if tone.poll() is not None or server.poll() is not None:
            raise RuntimeError("The test host or tone generator exited")
        desktop_status()


def sample_level(recording, samples=SAMPLES):
    size = samples * 2
    data = bytearray()
    while len(data) < size:
        if not select.select([recording], [], [], 3)[0]:
            raise TimeoutError("PulseAudio monitor stopped producing samples")
        part = os.read(recording.fileno(), size - len(data))
        if not part:
            raise RuntimeError("PulseAudio monitor closed")
        data.extend(part)
    pcm = array("h", data)
    x = sum(a * b for a, b in zip(pcm, SINE))
    y = sum(a * b for a, b in zip(pcm, COSINE))
    return 2 * math.hypot(x, y) / (INT16 * samples)


def report_level(label, level):
    line = f"PASS {label} · {FREQUENCY} Hz amplitude {level:.5f}"
    print(line, flush=True)
    if len(sys.argv) == 1:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print(f"- {line}", file=summary)


def measure(label, present):
    args = ["parec", "--device=rd534.monitor", "--channels=1", "--format=s16le",
            "--rate=48000", "--latency-msec=20"]
    deadline = time.monotonic() + TIMEOUT
    matches = 0
    longest = 0
    peak = 0.0
    with running(args, stdout=subprocess.PIPE) as recorder:
        while time.monotonic() < deadline:
            level = sample_level(recorder.stdout)
            peak = max(peak, level)
            matched = level > TONE if present else level < SILENCE
            matches = matches + 1 if matched else 0
            longest = max(longest, matches)
            if matches == CONSECUTIVE_WINDOWS:
                report_level(label, level)
                return
    raise AssertionError(f"{label} failed, peak {peak:.5f}, longest match "
                         f"{longest} of {CONSECUTIVE_WINDOWS} windows")


def session_window():
    # Audio can resume before Flutter publishes the reconnected tab's title.
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        matches = [row.split()[0] for row in command("wmctrl", "-l").splitlines() if "127.0.0.1" in row]
        if matches:
            window, = matches
            return window
        time.sleep(WINDOW_POLL_SECONDS)
    raise TimeoutError("Missing direct session window")


def connected():
    return bool(command("ss", "-Htn", "state", "established", "( dst 127.0.0.1 and dport = :21118 )"))


def verify_mute(viewer):
    window = session_window()
    command("xdotool", "windowactivate", "--sync", window)
    if viewer not in MUTE_SHORTCUT_VIEWERS:
        command("wmctrl", "-ir", window, "-b", "add,maximized_vert,maximized_horz")
    command("xdotool", "mousemove", "--window", window, "250", "240")
    for muted in (True, False):
        if viewer in MUTE_SHORTCUT_VIEWERS:
            command("xdotool", "key", "--delay", "80", "ctrl+alt+shift+s")
        else:
            from legacy_menu import toggle_mute
            toggle_mute(command)
        measure("muted" if muted else "unmuted", not muted)
        if not connected():
            raise AssertionError("Mute disconnected the session")


def verify_session(viewer, password, round_number):
    args = [binary(viewer), "--connect", TARGET, "--password", password]
    with running(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
        try:
            exercise_viewer(viewer, round_number)
        except Exception:
            desktop_status()
            raise
    measure("disconnected", False)


def exercise_viewer(viewer, round_number):
    measure(f"session {round_number}", True)
    if not connected():
        raise AssertionError("No established direct connection")
    if round_number == 1:
        verify_mute(viewer)
    command("wmctrl", "-ic", session_window())
    deadline = time.monotonic() + TIMEOUT
    while connected():
        if time.monotonic() >= deadline:
            raise TimeoutError("Peer did not disconnect")
        time.sleep(0.2)


def login_command(program, *arguments):
    # RustDesk waits for a logged-in desktop before opening the capture IPC.
    return ["sudo", "systemd-run", "--uid=rdhost", "--property=PAMName=login", "--quiet",
            "--setenv=XDG_SESSION_TYPE=x11", "--wait", "--pipe", "--collect",
            "/usr/bin/env", "-i", "HOME=/home/rdhost",
            "USER=rdhost", "LOGNAME=rdhost", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
            "XDG_RUNTIME_DIR=/home/rdhost/.rd534-runtime", "dbus-run-session", "--", "xvfb-run", "-n",
            "92", *DISPLAY_ARGS, sys.executable, program, *arguments]


@contextmanager
def host_session(sender, password, *, markers=False):
    args = login_command(__file__, sender)
    if markers:
        args.append("--markers")
    with running(args, stdin=subprocess.PIPE, text=True, cwd=BUNDLE) as server:
        server.stdin.write(password + "\n")
        server.stdin.flush()
        deadline = time.monotonic() + TIMEOUT
        while not command("ss", "-Hltn", "sport = :21118"):
            if server.poll() is not None or time.monotonic() >= deadline:
                raise TimeoutError("RustDesk host did not start the direct listener")
            time.sleep(0.25)
        measure("isolated controller", False)
        try:
            yield
        except Exception:
            server.stdin.write("?")
            raise
        finally:
            server.stdin.close()
            if server.wait(timeout=25) != 0:
                raise RuntimeError("Host did not shut down cleanly")


def controller():
    configure(False)
    sender = os.environ["HOST_VERSION"]
    viewer = os.environ["VIEWER_VERSION"]
    password = secrets.token_hex(16)
    with host_session(sender, password):
        for number in (1, 2):
            verify_session(viewer, password, number)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"\nVerified {sender} to {viewer} with isolated audio and reconnect.", file=summary)
        print("Verified mute and unmute in the same session.", file=summary)


if __name__ == "__main__":
    os.umask(0o077)
    audio_desktop()
    with running(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
        if len(sys.argv) >= 2:
            host(sys.argv[1])
        else:
            controller()
