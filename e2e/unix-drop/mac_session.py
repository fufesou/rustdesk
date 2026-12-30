"""Exercise the macOS Flutter build on a disposable GitHub desktop."""

import base64
import json
import os
from pathlib import Path
import re
import secrets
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
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            print("Verified", label, flush=True)
            return
        time.sleep(0.2)
    raise RuntimeError("Timed out waiting for " + label)


def start(*args):
    env = dict(os.environ, RUST_LOG="info,librustdesk::ui_session_interface=debug")
    with LOG.open("ab") as output:
        return sp.Popen([APP, *args], cwd=APP.parent, env=env, stdout=output, stderr=output)


def listening():
    status = sp.run(["lsof", "-nP", "-iTCP:21118", "-sTCP:LISTEN"], stdout=sp.DEVNULL, timeout=5)
    return status.returncode == 0


def server_ready(server):
    if server.poll() is not None:
        raise RuntimeError(f"Server exited with status {server.returncode}")
    return listening()


def startup_diagnostics(server):
    print("Server process status", server.poll())
    print("Configuration file count", len(list(CONFIG.glob("*.toml"))))
    if server.poll() is None:
        sample = LAB / "sample.txt"
        sp.run(["sample", str(server.pid), "1", "-file", sample], timeout=12)
        if sample.is_file():
            symbols = re.findall(r"\d+ +([\w:+.() -]{3,128}) +\(in ", sample.read_text(errors="replace"))
            print("Server stack", list(dict.fromkeys(symbols))[:35])
    reports = Path.home() / "Library/Logs/DiagnosticReports"
    for report in sorted(reports.glob("RustDesk*.ips"))[-3:]:
        details = json.loads(report.read_text().split("\n", 1)[1])
        reason = details.get("termination", {})
        print("Exit cause", reason.get("namespace"), reason.get("code"), reason.get("indicator"))
        print("Exception", details.get("exception", {}).get("type"))
    for line in logs().splitlines():
        if any(word in line for word in ["Library not loaded", "Symbol not found", "code signature"]):
            print(line[:180])


def verify():
    source = LAB / "files"
    dest = LAB / "rd-mac-live-drop"
    dest.mkdir()
    (source / "bundle/empty").mkdir(parents=True)
    nested = Path("bundle/résumé 测试.bin")
    content = bytes(i % 251 for i in range(SIZE))
    (source / nested).write_bytes(content)
    (source / "blank file.txt").write_bytes(b"")
    sp.run([LAB / "mac-drag"], timeout=40, check=True)
    wait_for("Finder promises", lambda: (dest / nested).is_file() and (dest / "blank file.txt").is_file())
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
    try:
        wait_for("direct service", lambda: server_ready(server))
    except Exception:
        startup_diagnostics(server)
        raise
    start("--connect", PORT, "--password", password)
    wait_for("login", lambda: "handle_peer_info :" in logs())
    assert "has_file_drop" in logs()
    wait_for("first frame", lambda: "Received first video frame" in logs())
    verify()


if __name__ == "__main__":
    assert sys.platform == "darwin" and os.environ["GITHUB_ACTIONS"] == "true"
    assert Path(os.environ["RUNNER_TEMP"]).resolve() in LAB.parents
    try:
        run()
    except Exception:
        data = logs()
        print("Application log lines", len(data.splitlines()))
        for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame",
                       "Login error", "Permission denied", "File drop IPC failed", "panicked at",
                       "Failed to write Finder drop", "Finder drop requires", "File drop cancelled",
                       "Could not start Finder drop", "Unhandled Exception", "ERROR"):
            print(marker, data.count(marker))
        raise
