"""Exercise the macOS Flutter build on a disposable GitHub desktop."""

import base64
import os
from pathlib import Path
import secrets
import socket
import subprocess as sp
import sys
import time

LAB = Path.cwd()
APP = LAB / "RustDesk.app/Contents/MacOS/RustDesk"
CONFIG = Path.home() / "Library/Preferences/com.carriez.RustDesk"
LOG = LAB / "session.log"
PORT = "127.0.0.1:21118"
SIZE = 2_097_201


def configure(password):
    (CONFIG / "peers").mkdir(parents=True)
    (CONFIG / "RustDesk.toml").write_text(f"password = '{password}'\n")
    (CONFIG / "RustDesk2.toml").write_text("""[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
enable-check-update = 'N'
approve-mode = 'password'
verification-method = 'use-permanent-password'
enable-file-transfer = 'Y'
enable-keyboard = 'Y'
""")
    (CONFIG / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n"
        "enable-open-new-connections-in-tabs = 'N'\n")
    (CONFIG / "RustDesk_default.toml").write_text(
        "[options]\nenable-file-copy-paste = 'Y'\nview_style = 'adaptive'\n")
    profile = """enable-file-copy-paste = true
view_style = 'adaptive'
disable_audio = true
[info]
platform = 'Mac OS'
"""
    for name in ["127.0.0.1", "base64_" + base64.b64encode(PORT.encode()).decode()]:
        (CONFIG / "peers" / (name + ".toml")).write_text(profile)


def logs():
    return LOG.read_text(errors="replace") if LOG.exists() else ""


def wait_for(label, check, seconds=45):
    start = time.monotonic()
    deadline = start + seconds
    while time.monotonic() < deadline:
        if check():
            print("Verified", label, "in", round(time.monotonic() - start, 1), "seconds", flush=True)
            return
        time.sleep(0.2)
    raise RuntimeError("Timed out waiting for " + label)


def start(*args):
    env = dict(os.environ, RUST_LOG="info,librustdesk::ui_session_interface=debug,librustdesk::ui_cm_interface=debug")
    with LOG.open("ab") as output:
        return sp.Popen([APP, *args], cwd=APP.parent, env=env, stdout=output, stderr=output)


def listening():
    status = sp.run(["lsof", "-nP", "-iTCP:21118", "-sTCP:LISTEN"], stdout=sp.DEVNULL, timeout=5)
    return status.returncode == 0


def server_ready(server):
    if server.poll() is not None:
        raise RuntimeError(f"Server exited with status {server.returncode}")
    return listening()


def verify(manager):
    source = LAB / "rd-mac-source"
    dest = LAB / "rd-mac-live-drop"
    dest.mkdir()
    (source / "bundle/empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    content = bytes(i % 251 for i in range(SIZE))
    (source / nested).write_bytes(content)
    (source / "blank file.txt").write_bytes(b"")
    sp.run([LAB / "mac-drag"], timeout=60, check=True)
    report = LAB / "manager.sample"
    observer = sp.Popen(["sample", str(manager.pid), "10", "50", "-file", report],
                        stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    try:
        wait_for("Finder promises", lambda: (dest / nested).is_file() and (dest / "blank file.txt").is_file())
    finally:
        print("Manager probe", observer.wait(timeout=30), "state", manager.poll())
        if report.is_file():
            data = report.read_text(errors="replace")
            for marker in ("RDFinderDrop", "rd_finder_drop", "waitForPromises", "waitUntilDate:",
                           "filePromiseProvider:", "writeItem:", "file_drop::Reader", "recv_timeout",
                           "NSDraggingSession", "file_drop::native", "send_raw", "NSDragManager"):
                print("Stage", marker, data.count(marker))
    assert (source / nested).read_bytes() == content
    assert (dest / nested).read_bytes() == content
    assert (dest / "bundle/empty").is_dir()
    assert (dest / "blank file.txt").read_bytes() == b""
    print("Verified macOS Flutter, Finder, Unicode, empty directory and file,", SIZE, "bytes")


def run():
    assert not CONFIG.exists() and not listening()
    password = secrets.token_hex(12)
    configure(password)
    server = start("--server")
    wait_for("direct service", lambda: server_ready(server))
    start()
    wait_for("main window", lambda: "handled by uni links:" in logs())
    manager = start("--cm")
    endpoint = Path(f"/tmp/RustDesk-{os.getuid()}/ipc_cm")
    wait_for("connection manager socket", endpoint.is_socket)
    # Hold the readiness connection until the slow debug viewer has signed in.
    with socket.socket(socket.AF_UNIX) as ready:
        ready.connect(str(endpoint))
        start("--connect", PORT, "--password", password)
        wait_for("login", lambda: "handle_peer_info :" in logs())
        wait_for("connection manager login", lambda: "conn_id: " in logs())
    assert "has_file_drop" in logs()
    wait_for("first frame", lambda: "Received first video frame" in logs())
    verify(manager)


if __name__ == "__main__":
    assert sys.platform == "darwin" and os.environ["GITHUB_ACTIONS"] == "true"
    assert Path(os.environ["RUNNER_TEMP"]).resolve() in LAB.parents
    try:
        run()
    except Exception:
        data = logs()
        print("Application log lines", len(data.splitlines()))
        print("Destination entries", len(list((LAB / "rd-mac-live-drop").rglob("*"))))
        for name in ["bundle", "blank file.txt"]:
            print("Item on desktop", name, (Path.home() / "Desktop" / name).exists())
        for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame",
                       "handled by uni links:", "ipc to connection manager exit", "conn_id: ",
                       "No main window app found", "Failed to connect to connection manager",
                       "Missing Flutter window", "registerFileDrop", "_handleMethodChannel:", "PlatformException",
                       "Login error", "Permission denied", "File drop IPC failed", "panicked at",
                       "Failed to write Finder drop", "Finder drop requires", "File drop cancelled",
                       "Could not start Finder drop", "Unhandled Exception", "ERROR"):
            print(marker, data.count(marker))
        raise
