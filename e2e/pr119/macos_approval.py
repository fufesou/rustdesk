"""Approve a real incoming macOS Flutter connection and receive its desktop keyframe."""

import argparse
import os
import signal
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

from controller import Session, proto
from windows_controller import ADDRESS, approve


def wait_for(description, probe, process, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{description}: process exited with status {process.returncode}")
        if value := probe():
            return value
        time.sleep(0.1)
    raise TimeoutError(description)


def cm_pid(binary):
    rows = subprocess.check_output(["ps", "-axww", "-o", "pid=,command="], text=True)
    for row in rows.splitlines():
        pid, _, command = row.strip().partition(" ")
        if command.lstrip() == f"{binary} --cm":
            return pid


def listening(pid):
    return subprocess.run(
        ["lsof", "-nP", "-a", "-p", str(pid), "-iTCP:21118", "-sTCP:LISTEN"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
    ).returncode == 0


def owns_cm_listener(pid):
    sockets = subprocess.run(["lsof", "-nP", "-a", "-p", pid, "-U", "-Fn"],
                             capture_output=True, text=True, timeout=5)
    return any(line.startswith("n/") and line.endswith("/ipc_cm") for line in sockets.stdout.splitlines())


def stop_group(process):
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=15)


def check_connection(host, click, state):
    wait_for("The PR host did not own its direct listener", lambda: listening(host.pid), host)
    with socket.create_connection(ADDRESS, timeout=10) as sock, ThreadPoolExecutor(1) as pool:
        session = Session(sock)
        pending = state / "pending"
        login = pool.submit(approve, session, pending)
        try:
            wait_for("The host did not request click approval", pending.is_file, host)
            pid = wait_for("The host did not launch its CM", lambda: cm_pid(host.args[0]), host)
            wait_for("The host-launched CM did not own its IPC listener", lambda: owns_cm_listener(pid), host)
            print("PASS: the host required click approval and launched the listening CM", flush=True)
            subprocess.run([click, pid], check=True, timeout=40)
            login.result()
            print("PASS: the real CM click produced an authenticated desktop login", flush=True)
            session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
            session.wait_for("a nonempty desktop keyframe after approval",
                             lambda m: any(f.key and f.data for f in m.video_frame.vp8s.frames))
            print("PASS: the controller received a nonempty VP8 desktop keyframe", flush=True)
            session.send(proto.Message(misc=proto.Misc(close_reason="Desktop check complete")))
        except Exception:
            if not pending.is_file() and login.done():
                login.result()
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            raise


def run(binary, click, state):
    home = state / "home"
    prefs = home / "Library/Preferences/com.carriez.RustDesk"
    prefs.mkdir(parents=True)
    (prefs / "RustDesk2.toml").write_text(
        "[options]\napprove-mode = 'click'\ndirect-server = 'Y'\n"
        "custom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n"
        "whitelist = '127.0.0.1'\n"
    )
    with subprocess.Popen([binary, "--server"], env=dict(os.environ, HOME=str(home)),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True) as host:
        try:
            check_connection(host, click, state)
        finally:
            stop_group(host)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("click", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pr119-mac-approval-") as directory:
        run(args.binary.resolve(strict=True), args.click.resolve(strict=True), Path(directory))
