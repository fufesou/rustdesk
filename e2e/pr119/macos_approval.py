"""Approve an incoming connection in the real macOS Flutter CM and receive its desktop frame."""

import argparse
import os
import signal
import socket
import subprocess
import tempfile
import time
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
    prefix = f"{binary} --cm"
    for row in rows.splitlines():
        pid, _, command = row.strip().partition(" ")
        if command.lstrip() == prefix or command.lstrip().startswith(prefix + " "):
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


def check_connection(host, state):
    wait_for("The PR host did not own the direct listener", lambda: listening(host.pid), host)
    with socket.create_connection(ADDRESS, timeout=10) as sock:
        session = Session(sock)
        pending = state / "pending"
        try:
            approve(session, pending)
        finally:
            if pending.exists():
                print("PASS: the host required click approval for the incoming request", flush=True)
        print("PASS: the real CM click produced an authenticated desktop login", flush=True)
        session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        session.wait_for("a nonempty desktop keyframe after approval",
                         lambda m: any(f.key and f.data for f in m.video_frame.vp8s.frames))
        print("PASS: the controller received a nonempty VP8 desktop keyframe", flush=True)
        session.send(proto.Message(misc=proto.Misc(close_reason="Desktop check complete")))


def run(binary, project, state):
    home = state / "home"
    prefs = home / "Library/Preferences/com.carriez.RustDesk"
    prefs.mkdir(parents=True)
    (prefs / "RustDesk2.toml").write_text(
        "[options]\napprove-mode = 'click'\ndirect-server = 'Y'\n"
        "custom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n"
        "whitelist = '127.0.0.1'\n"
    )
    command = ["xcodebuild", "test-without-building", "-project", str(project / "Approval.xcodeproj"),
               "-scheme", "Approval", "-destination", "platform=macOS",
               "-derivedDataPath", str(project / "build"), "-parallel-testing-enabled", "NO"]
    env = dict(os.environ, TEST_RUNNER_RD119_BUNDLE=str(binary.parents[2]), TEST_RUNNER_RD119_HOME=str(home))
    with subprocess.Popen(command, env=env, start_new_session=True) as driver:
        try:
            pid = wait_for("XCTest did not launch the PR bundle in CM mode", lambda: cm_pid(binary), driver, 90)
            wait_for("The displayed CM did not own its IPC listener", lambda: owns_cm_listener(pid), driver)
            print("PASS: the UI test's CM owns the application IPC listener", flush=True)
            with subprocess.Popen([binary, "--server"], env=dict(os.environ, HOME=str(home)),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as host:
                try:
                    check_connection(host, state)
                    if driver.wait(timeout=45):
                        raise RuntimeError("XCTest failed to click the CM Accept control")
                finally:
                    stop_group(host)
        finally:
            if driver.poll() is None:
                stop_group(driver)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("project", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pr119-mac-approval-") as directory:
        run(args.binary.resolve(strict=True), args.project.resolve(strict=True), Path(directory))
