"""Run both Flutter controllers against one native host on an isolated runner."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

from run import ROOT, FLUTTER, target

TEMP = Path(os.environ["RUNNER_TEMP"])
EVENTS = TEMP / "target.txt"
HOST = Path(os.environ["HOST"])
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
TEST = "issue13011_desktop_test.dart"
LOGIN_PORT = 21118
STARTUP_SECONDS = 35
POLL_SECONDS = .1
CLIENT_SECONDS = 180
INPUTS = ("common/widgets/gestures.dart", "common/widgets/remote_input.dart",
          "mobile/pages/remote_page.dart", "models/input_model.dart", "models/model.dart")


def configure():
    if WINDOWS:
        config = Path(os.environ["APPDATA"]) / "RustDesk/config"
    elif MAC:
        config = Path.home() / "Library/Preferences/com.carriez.RustDesk"
    else:
        config = Path(os.environ["XDG_CONFIG_HOME"]) / "rustdesk"
    config.mkdir(parents=True)
    password = secrets.token_hex(16)
    (TEMP / "password").write_text(password)
    (config / "RustDesk.toml").write_text(f"password = '{password}'\n")
    (config / "RustDesk2.toml").write_text(
        "[options]\ndirect-server = 'Y'\ncustom-rendezvous-server = '127.0.0.1'\n"
        "enable-lan-discovery = 'N'\nenable-check-update = 'N'\n"
        "whitelist = '127.0.0.1/32,::1/128'\napprove-mode = 'password'\n"
        "verification-method = 'use-permanent-password'\n"
    )


def tk_target():
    import tkinter as tk

    if WINDOWS:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    window = tk.Tk()
    window.overrideredirect(True)
    window.geometry(f"{window.winfo_screenwidth()}x{window.winfo_screenheight()}+0+0")
    window.attributes("-topmost", True)
    window.bind("<ButtonPress-1>", lambda e: print("down background", e.x_root, e.y_root))
    window.bind("<ButtonRelease-1>", lambda e: print("up background", e.x_root, e.y_root))
    window.bind("<MouseWheel>", lambda e: print("scroll", e.delta))
    window.bind("<Control-MouseWheel>", lambda e: print("zoom", e.delta))
    if not WINDOWS:
        window.bind("<Button-4>", lambda _: print("scroll", 1))
        window.bind("<Button-5>", lambda _: print("scroll", -1))
    window.update()
    window.focus_force()
    print("ready")
    window.mainloop()


@contextmanager
def running(command, output):
    # Only the host logs contain session details. Keep target errors visible.
    host = command[0] == str(HOST)
    with subprocess.Popen(command, stdout=output, stderr=subprocess.DEVNULL if host else None,
                          cwd=HOST.parent if host else ROOT) as proc:
        try:
            yield proc
            if proc.poll() is not None:
                raise RuntimeError(f"{command[0]} exited early with {proc.returncode}")
        finally:
            proc.terminate()
            proc.wait(timeout=10)


@contextmanager
def receiver():
    if MAC:
        (TEMP / "targets.json").write_text("[]")
        with target(TEMP, TEMP / "password"):
            yield
    else:
        with EVENTS.open("wb") as output, running([sys.executable, "-u", __file__, "target"], output):
            yield


def wait_for_server(server):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"Desktop host exited with {server.returncode}")
        with socket.socket() as connection:
            connection.settimeout(POLL_SECONDS)
            if not connection.connect_ex(("127.0.0.1", LOGIN_PORT)):
                return
        time.sleep(POLL_SECONDS)
    raise TimeoutError("Desktop host failed to listen on loopback")


def replay(label):
    print(f"Controller: {label}")
    result = TEMP / f"{label}.txt"
    log = TEMP / f"{label}-controller.log"
    env = dict(os.environ, TRACE_DIR=str(TEMP), RESULTS=str(result), ISSUE13011="desktop")
    env["PATH"] = str(Path(env["LIBRARY"]).parent) + os.pathsep + env["PATH"]
    command = ["flutter.bat" if WINDOWS else "flutter", "--no-version-check", "test", "--no-pub",
               "--timeout", "60s", "-r", "expanded", f"test/{TEST}"]
    start = len(EVENTS.read_text().splitlines())
    with log.open("wb") as output:
        client = subprocess.run(command, cwd=FLUTTER, env=env, stdout=output,
                                stderr=subprocess.STDOUT, timeout=CLIENT_SECONDS)
    print("Receiver events:", EVENTS.read_text().splitlines()[start:])
    if result.is_file():
        print(result.read_text())
    if client.returncode:
        for line in log.read_text(errors="replace").splitlines():
            if any(tag in line for tag in ("Expected:", "Actual:", "Error:", "Exception:", "Bad state:",
                                           "was thrown", "MissingPlugin", "Failed to load", TEST + ":")):
                print(line[:280])
        raise RuntimeError(f"Flutter failed for {label}, exit {client.returncode}")
    lines = result.read_text().splitlines()
    metrics = [s for s in lines if s.startswith(("Direct ", "Hover X", "Mouse ", "Trackpad ", "Touch "))]
    if not any(s.startswith("Trackpad pinch ") for s in metrics):
        raise AssertionError("No completed trackpad replay")
    if not MAC and not any(s.startswith("Touch scale sent ") for s in metrics):
        raise AssertionError("No completed touchscreen replay")
    return metrics


def main():
    configure()
    for name in (TEST, "issue13011_ipad_pointer_test.dart", "issue13011_mac.dart"):
        (FLUTTER / "test" / name).write_bytes((ROOT / "flutter/test" / name).read_bytes())
    with running([str(HOST), "--server"], subprocess.DEVNULL) as server:
        wait_for_server(server)
        with receiver():
            deadline = time.monotonic() + STARTUP_SECONDS
            while not EVENTS.read_text().startswith("ready"):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native click and wheel target did not start")
                time.sleep(POLL_SECONDS)
            master = replay("master")
            for name in INPUTS:
                (FLUTTER / "lib" / name).write_bytes((ROOT / "candidate/flutter/lib" / name).read_bytes())
            candidate = replay("candidate")
            if master != candidate:
                raise AssertionError(f"Desktop input changed: {master} -> {candidate}")
            print("Matched master over both direct sessions.")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Requires a disposable hosted runner")
    if sys.argv[1:] == ["target"]:
        tk_target()
    else:
        main()
