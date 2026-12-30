"""Exercise the macOS Flutter build on a disposable GitHub desktop."""

import base64
import os
from pathlib import Path
import re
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
        "enable-open-new-connections-in-tabs = 'N'\n"
        "[ui_flutter]\nremoteMenubarState = '{\"pin\":true}'\n")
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


def connected():
    state = sp.run(["lsof", "-nP", "-iTCP:21118", "-sTCP:ESTABLISHED"], stdout=sp.DEVNULL, timeout=5)
    assert state.returncode in (0, 1)
    return state.returncode == 0


def clipboard_count():
    return int(sp.check_output([LAB / "mac-drag", "--clipboard-count"], timeout=5))


def review_count():
    match = re.search(r"RD_FILE_LIMIT soft=(\d+) hard=(\d+)", logs())
    assert match, "The viewer did not report RLIMIT_NOFILE"
    soft, hard = map(int, match.groups())
    maximum_files = 16_384 - 1
    count = min(soft, maximum_files)
    print("Live Mac viewer RLIMIT_NOFILE", soft, hard, "folder files", count)
    return count


def verify():
    source = LAB / "rd-mac-source"
    dest = LAB / "rd-mac-live-drop"
    dest.mkdir()
    (source / "bundle/empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    content = bytes(i % 251 for i in range(SIZE))
    (source / nested).write_bytes(content)
    (source / "blank file.txt").write_bytes(b"")
    before = clipboard_count()
    sp.run([LAB / "mac-drag"], timeout=60, check=True)
    wait_for("Finder promises", lambda: (dest / nested).is_file() and (dest / "blank file.txt").is_file())
    assert connected() and clipboard_count() == before

    count = review_count() if os.environ.get("REVIEW_LIMITS") == "true" else 1
    second = Path("second/another.txt")
    data = b"Second drop on the same connection"
    (source / second).parent.mkdir()
    (source / second).write_bytes(data)
    for i in range(count - 1):
        (source / "second" / str(i)).touch()
    assert not (dest / second).exists()
    sp.run([LAB / "mac-drag", "--second"], timeout=60, check=True)
    error = "RD_FILE_LIMIT EMFILE"
    wait_for("second Finder promise", lambda: (dest / second).is_file() or error in logs())
    assert connected() and clipboard_count() == before
    if error in logs():
        assert not (dest / "second").exists()
        assert (source / second).read_bytes() == data
        print("Observed EMFILE before delivery, intact source and live session", count)
        raise AssertionError("Viewer ran out of file descriptors before the protocol limit")
    assert len(list((dest / "second").iterdir())) == count
    print("Verified macOS folder with", count, "files")
    assert (source / second).read_bytes() == (dest / second).read_bytes() == data
    assert logs().count("handle_peer_info :") == 1, "Viewer reconnected between drops"
    assert (source / nested).read_bytes() == content
    assert (dest / nested).read_bytes() == content
    assert (dest / "bundle/empty").is_dir()
    assert (dest / "blank file.txt").read_bytes() == b""
    print("Verified two Finder drops in one session with unchanged clipboard")
    print("Verified macOS Flutter, Finder, Unicode, empty directory and file,", SIZE, "bytes")


def run():
    assert not CONFIG.exists() and not listening()
    password = secrets.token_hex(12)
    configure(password)
    server = start("--server")
    wait_for("direct service", lambda: server_ready(server))
    start()
    wait_for("main window", lambda: "handled by uni links:" in logs())
    start("--cm")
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
    verify()
    assert connected(), "Session closed before the toolbar click"
    sp.run([LAB / "mac-drag", "--close"], timeout=35, check=True)
    wait_for("disconnected via toolbar", lambda: not connected(), seconds=15)
    assert server.poll() is None, "Server exited during disconnect"


if __name__ == "__main__":
    assert sys.platform == "darwin" and os.environ["GITHUB_ACTIONS"] == "true"
    assert Path(os.environ["RUNNER_TEMP"]).resolve() in LAB.parents
    try:
        run()
    except Exception:
        data = logs()
        print("Application log lines", len(data.splitlines()))
        print("Destination entries", len(list((LAB / "rd-mac-live-drop").rglob("*"))))
        for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame",
                       "handled by uni links:", "ipc to connection manager exit", "conn_id: ",
                       "No main window app found", "Failed to connect to connection manager",
                       "Missing Flutter window", "registerFileDrop", "_handleMethodChannel:", "PlatformException",
                       "Login error", "Permission denied", "File drop IPC failed", "panicked at",
                       "Failed to write Finder drop", "Finder drop requires", "File drop cancelled",
                       "Could not start Finder drop", "Unhandled Exception", "ERROR"):
            print(marker, data.count(marker))
        raise
