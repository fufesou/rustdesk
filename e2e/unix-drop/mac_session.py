"""Exercise the macOS Flutter build on a disposable GitHub desktop."""

import base64
import os
from pathlib import Path
import re
import resource
import secrets
import socket
import subprocess as sp
import sys
import time

from mac_trace import EMFILE, displayed_error, report

LAB = Path.cwd()
APP = LAB / "RustDesk.app/Contents/MacOS/RustDesk"
CONFIG = Path.home() / "Library/Preferences/com.carriez.RustDesk"
LOG = LAB / "session.log"
PORT = "127.0.0.1:21118"
SIZE = 2_097_201
STEP_TIMEOUT = 45
FOLDER_TIMEOUT = 180
RELEASE_FILES = int(os.environ.get("RELEASE_FILES", "0"))
LAUNCH = RELEASE_FILES > 0 or os.environ.get("REVIEW_LAUNCH") == "true"
LOG_DIR = Path.home() / "Library/Logs/RustDesk"
LAUNCHER_LIMIT = 1531
REVIEW_FILES = 250
VIEWER_OUT = LAB / "viewer.out"
VIEWER_ERR = LAB / "viewer.err"
RUST_LOG = "info,librustdesk::ui_session_interface=debug,librustdesk::ui_cm_interface=debug"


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
    paths = [LOG, VIEWER_OUT, VIEWER_ERR]
    if RELEASE_FILES:
        paths.extend(LOG_DIR.rglob("*.log"))
    return "\n".join(p.read_text(errors="replace") for p in paths if p.is_file())


def wait_for(label, check, seconds=STEP_TIMEOUT):
    start = time.monotonic()
    deadline = start + seconds
    while time.monotonic() < deadline:
        if check():
            print("Verified", label, "in", round(time.monotonic() - start, 1), "seconds", flush=True)
            return
        time.sleep(0.2)
    raise RuntimeError("Timed out waiting for " + label)


def start(*args):
    if LAUNCH and not args:
        VIEWER_OUT.touch()
        VIEWER_ERR.touch()
        sp.run(["/usr/bin/open", "-n", "--stdout", VIEWER_OUT, "--stderr", VIEWER_ERR,
                "--env", "RUST_LOG=" + RUST_LOG, LAB / "RustDesk.app"], check=True, timeout=20)
        return
    env = dict(os.environ, RUST_LOG=RUST_LOG)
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


def launch_count():
    def sample(log, stage):
        match = re.search(r"RD_FILE_" + stage + r" soft=(\d+) hard=(\d+) pid=(\d+) parent=(\d+)", log)
        assert match, "Missing descriptor measurement at " + stage
        return tuple(map(int, match.groups()))

    control = sample(LOG.read_text(errors="replace"), "START")
    viewer = VIEWER_ERR.read_text(errors="replace")
    entry = sample(viewer, "START")
    drag = sample(viewer, "LIMIT")
    print("Direct RustDesk subprocess soft/hard", *control[:2])
    print("LaunchServices RustDesk entry soft/hard", *entry[:2], "parent launchd", entry[3] == 1)
    print("Live Flutter viewer drop soft/hard", *drag[:2], "same process", drag[2] == entry[2])
    assert control[:2] == (LAUNCHER_LIMIT, LAUNCHER_LIMIT) and control[3] == os.getpid()
    assert entry[3] == 1 and entry[2] == drag[2] and entry[:2] != control[:2]
    return RELEASE_FILES or REVIEW_FILES


def release_capacity():
    viewer = VIEWER_ERR.read_text(errors="replace")
    samples = re.findall(r"RD_FILE_LIMIT soft=(\d+) hard=\d+ pid=(\d+) parent=\d+ occupied=(\d+)", viewer)
    assert len(samples) == 1, "Expected one AppKit folder drop"
    soft, _, occupied = map(int, samples[-1])
    print("Release folder callback soft limit", soft, "occupied", occupied, "available", soft - occupied)


def report_release_failure(data):
    stderr = VIEWER_ERR.read_text(errors="replace")
    sample = re.search(r"RD_FILE_LIMIT soft=\d+ hard=\d+ pid=(\d+) ", stderr)
    if sample:
        state = sp.run(["ps", "-p", sample[1], "-o", "stat="], text=True, stdout=sp.PIPE, timeout=5)
        assert state.returncode in (0, 1)
        alive = state.returncode == 0 and not state.stdout.strip().startswith("Z")
        print("Viewer alive", alive, "TCP established", connected(), "server listening", listening())
    print("Viewer stderr panics", stderr.count("panicked at"), "EMFILE", stderr.count("Too many open files"))
    # Report only source locations and fixed error markers from the disposable desktop.
    for match in re.finditer(r"panicked at ([\w./-]+\.rs:\d+:\d+)", data):
        site = "/".join(match[1].split("/")[-4:])
        message = data[match.start():].splitlines()[:3]
        print("Panic site", site, "in viewer stderr", match[0] in stderr,
              "EMFILE in panic", any("Too many open files" in line for line in message),
              "runtime build failed", any("Failed building the Runtime" in line for line in message))


def review_count():
    if LAUNCH:
        return launch_count()
    if os.environ.get("REVIEW_LIMITS") != "true":
        return 1
    match = re.search(r"RD_FILE_LIMIT soft=(\d+) hard=(\d+)", logs())
    assert match, "The viewer did not report RLIMIT_NOFILE"
    soft, hard = map(int, match.groups())
    maximum_files = 16_384 - 1
    count = min(soft, maximum_files)
    print("Live Mac viewer RLIMIT_NOFILE", soft, hard, "folder files", count)
    return count


def check_folder(folder, count, data):
    files = list(folder.iterdir())
    assert {f.name for f in files} == {"another.txt", *(str(i) for i in range(count - 1))}
    assert (folder / "another.txt").read_bytes() == data
    assert all(f.read_bytes() == f.name.encode() for f in files if f.name != "another.txt")


def control_drop(source, dest, before):
    (source / "bundle/empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    content = bytes(i % 251 for i in range(SIZE))
    (source / nested).write_bytes(content)
    (source / "blank file.txt").write_bytes(b"")
    sp.run([LAB / "mac-drag"], timeout=60, check=True)
    wait_for("Finder promises", lambda: (dest / nested).is_file() and (dest / "blank file.txt").is_file())
    assert connected() and clipboard_count() == before
    assert (source / nested).read_bytes() == (dest / nested).read_bytes() == content
    assert (dest / "bundle/empty").is_dir()
    assert (dest / "blank file.txt").read_bytes() == b""


def verify():
    source = LAB / "rd-mac-source"
    dest = LAB / "rd-mac-live-drop"
    dest.mkdir()
    before = clipboard_count()
    if not RELEASE_FILES:
        control_drop(source, dest, before)
    count = RELEASE_FILES or review_count()
    print("First drag folder files" if RELEASE_FILES else "Second drag folder files", count)
    second = Path("second/another.txt")
    data = bytes(i % 251 for i in range(SIZE)) if RELEASE_FILES else b"RustDesk Finder folder payload"
    (source / second).parent.mkdir(parents=True)
    (source / second).write_bytes(data)
    for i in range(count - 1):
        (source / "second" / str(i)).write_bytes(str(i).encode())
    print("Nonempty folder files", count, "largest payload bytes", len(data))
    assert not (dest / second).exists()
    mode = "--folder" if RELEASE_FILES else "--second"
    sp.run([LAB / "mac-drag", mode], timeout=60, check=True)
    if RELEASE_FILES:
        launch_count()
        release_capacity()
    wait_for("folder delivery or displayed error", lambda: displayed_error(logs()) or
             ((dest / second).is_file() and len(list((dest / "second").iterdir())) == count),
             seconds=FOLDER_TIMEOUT if RELEASE_FILES > REVIEW_FILES else STEP_TIMEOUT)
    assert connected() and clipboard_count() == before
    assert logs().count("handle_peer_info :") == 1, "Viewer reconnected between drops"
    check_folder(source / "second", count, data)
    if EMFILE in logs():
        assert not (dest / "second").exists()
        print("Observed EMFILE before delivery, intact source and live session", count)
        raise AssertionError("Viewer ran out of file descriptors before the protocol limit")
    if "RD_DROP viewer_error" in logs():
        raise AssertionError("The viewer reported a file drop error")
    check_folder(dest / "second", count, data)
    print("Verified macOS folder with", count, "files")
    if RELEASE_FILES:
        print("Verified first Finder drop with unchanged clipboard")
    else:
        print("Verified two Finder drops in one session with unchanged clipboard")
        print("Verified macOS Flutter, Finder, Unicode, empty directory and file,", SIZE, "bytes")


def run():
    assert not CONFIG.exists() and not listening()
    if LAUNCH:
        print("Runner script soft/hard", *resource.getrlimit(resource.RLIMIT_NOFILE))
        print("Login maxfiles", sp.check_output(["launchctl", "limit", "maxfiles"], text=True).strip())
        # Confine the sentinel to this disposable launcher and its directly spawned children.
        resource.setrlimit(resource.RLIMIT_NOFILE, (LAUNCHER_LIMIT, LAUNCHER_LIMIT))
    password = secrets.token_hex(12)
    configure(password)
    server = start("--server")
    wait_for("direct service", lambda: server_ready(server))
    start()
    ready_marker = "RD_MAIN_READY" if RELEASE_FILES else "handled by uni links:"
    wait_for("main window", lambda: ready_marker in logs())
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
        if RELEASE_FILES:
            report(logs())
    except Exception:
        data = logs()
        if RELEASE_FILES and VIEWER_ERR.is_file():
            report_release_failure(data)
            report(data)
        print("Application log lines", len(data.splitlines()))
        print("Destination entries", len(list((LAB / "rd-mac-live-drop").rglob("*"))))
        for marker in ("RD_MAIN_READY", "RD_FILE_START", "RD_FILE_LIMIT", "RD_FILE_LIMIT EMFILE",
                       "handle_peer_info :", "has_file_drop", "Received first video frame",
                       "handled by uni links:", "ipc to connection manager exit", "conn_id: ",
                       "No main window app found", "Failed to connect to connection manager",
                       "Missing Flutter window", "registerFileDrop", "_handleMethodChannel:", "PlatformException",
                       "Login error", "Permission denied", "File drop IPC failed", "panicked at",
                       "Failed to write Finder drop", "Finder drop requires", "File drop cancelled",
                       "Could not start Finder drop", "Drop files onto a Finder folder or the desktop",
                       "Finder drop timed out", "Finder did not request the promised files",
                       "Too many open files", "Unhandled Exception", "ERROR"):
            print(marker, data.count(marker))
        raise
