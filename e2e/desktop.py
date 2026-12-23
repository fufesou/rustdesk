"""Run an authenticated, isolated RustDesk pair and observe the desktop cursor."""
import ctypes as c
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

ROOT = Path(os.environ["RUNNER_TEMP"])
TRACE = ROOT / "mouse-observer"
PORT = 21118
WINDOWS = sys.platform == "win32"
LOGIN_SECONDS = 35
TEST_SECONDS = 180
POLL_SECONDS = 0.002


def configure():
    if WINDOWS:
        config = Path(os.environ["APPDATA"]) / "RustDesk/config"
    else:
        config = Path.home() / "Library/Preferences/com.carriez.RustDesk"
    config.mkdir(parents=True, exist_ok=False)
    TRACE.mkdir()
    password = secrets.token_hex(16)
    (TRACE / "password").write_text(password)
    (config / "RustDesk.toml").write_text(f"password = '{password}'\n")
    (config / "RustDesk2.toml").write_text(
        "[options]\ndirect-server = 'Y'\ncustom-rendezvous-server = '127.0.0.1'\n"
        "enable-lan-discovery = 'N'\nenable-check-update = 'N'\n"
        "whitelist = '127.0.0.1/32,::1/128'\napprove-mode = 'password'\n"
        "verification-method = 'use-permanent-password'\n"
    )


def windows_cursor():
    from ctypes import wintypes
    user = c.windll.user32
    user.SetProcessDPIAware()
    point = wintypes.POINT()

    def read():
        if not user.GetCursorPos(c.byref(point)):
            raise c.WinError()
        return point.x, bool(user.GetAsyncKeyState(1) & 0x8000)
    return read


def mac_cursor():
    class Point(c.Structure):
        _fields_ = [("x", c.c_double), ("y", c.c_double)]

    cg = c.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cg.CGEventCreate.restype = c.c_void_p
    cg.CGEventGetLocation.restype = Point
    cg.CGEventGetLocation.argtypes = [c.c_void_p]
    cg.CGEventSourceButtonState.restype = c.c_bool
    cf.CFRelease.argtypes = [c.c_void_p]

    def read():
        event = cg.CGEventCreate(None)
        if not event:
            raise RuntimeError("No macOS cursor event")
        point = cg.CGEventGetLocation(event)
        cf.CFRelease(event)
        return round(point.x), cg.CGEventSourceButtonState(0, 0)
    return read


@contextmanager
def host(*, reuse_config_with=None):
    if reuse_config_with is None:
        configure()
    exe = Path(reuse_config_with if reuse_config_with is not None else os.environ["HOST"])
    with subprocess.Popen([str(exe), "--server"], cwd=exe.parent,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
        try:
            deadline = time.monotonic() + LOGIN_SECONDS
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    raise RuntimeError(f"Server exited with {server.returncode}")
                with socket.socket() as sock:
                    sock.settimeout(0.3)
                    if sock.connect_ex(("127.0.0.1", PORT)) == 0:
                        print("MOUSE direct server ready", flush=True)
                        yield
                        return
                time.sleep(0.2)
            raise TimeoutError("Direct server not listening")
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)


def observe(process):
    read = windows_cursor() if WINDOWS else mac_cursor()
    print("MOUSE observation clock", time.get_clock_info("perf_counter"), flush=True)
    x, held = read()
    start = time.monotonic()
    with (TRACE / "mouse-order.txt").open("w", buffering=1) as log:
        while process.poll() is None:
            if time.monotonic() - start > TEST_SECONDS:
                process.kill()
                raise TimeoutError("Controller exceeded timeout")
            new_x, down = read()
            timestamp = time.perf_counter()
            if new_x != x:
                log.write(f"move {timestamp} {new_x}\n")
            if held != down:
                log.write(f"{'down' if down else 'up'} {timestamp} {new_x}\n")
            x, held = new_x, down
            time.sleep(POLL_SECONDS)
    print("MOUSE OS transitions", [line.split()[::2] for line in Path(log.name).read_text().splitlines()
                                   if not line.startswith("move ")])


def run():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Requires an ephemeral runner")
    env = os.environ.copy()
    env["TRACE_DIR"] = str(TRACE)
    env["PATH"] = str(Path(env["LIBRARY"]).parent) + os.pathsep + env["PATH"]
    cmd = ["flutter.bat" if WINDOWS else "flutter", "--no-version-check", "test",
           "--no-pub", "-r", "expanded", "test/runner_mouse_test.dart"]
    with host(), (ROOT / "controller.log").open("wb") as output:
        with subprocess.Popen(cmd, env=env, stdout=output, stderr=subprocess.STDOUT) as process:
            observe(process)
            if process.returncode:
                raise RuntimeError(f"Flutter exited with {process.returncode}")


if __name__ == "__main__":
    run()
