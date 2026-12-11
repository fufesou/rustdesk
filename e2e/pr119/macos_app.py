"""Exercise the existing macOS application's main IPC and URL handoff."""

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from main_ipc import CLIENT_ID, COMMAND_TIMEOUT, SERVER_ID, check_live_response, read_id


def profile(home, test_id):
    config = home / "Library" / "Preferences" / "com.carriez.RustDesk"
    config.mkdir(parents=True)
    (config / "RustDesk.toml").write_text(f'id = "{test_id}"\n', encoding="utf-8")
    (config / "RustDesk2.toml").write_text(
        '[options]\ncustom-rendezvous-server = "127.0.0.1"\nstop-service = "Y"\n',
        encoding="utf-8",
    )
    return {**os.environ, "HOME": str(home)}


def check_url_handoff(binary, env, app):
    wait_for_url_listener(app)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(COMMAND_TIMEOUT)
        port = listener.getsockname()[1]
        subprocess.run(
            [binary, "--connect", f"127.0.0.1:{port}"],
            env=env,
            check=True,
            timeout=COMMAND_TIMEOUT,
        )
        connection, _ = listener.accept()
        with connection:
            sockets = subprocess.run(
                ["/usr/sbin/lsof", "-nP", "-a", "-p", str(app.pid),
                 f"-iTCP@127.0.0.1:{port}", "-sTCP:ESTABLISHED"],
                capture_output=True,
                text=True,
                check=False,
                timeout=COMMAND_TIMEOUT,
            )
            if sockets.returncode or f"->127.0.0.1:{port}" not in sockets.stdout:
                raise RuntimeError("The running application did not open the forwarded target")


def wait_for_url_listener(app):
    deadline = time.monotonic() + COMMAND_TIMEOUT
    while time.monotonic() < deadline:
        if app.poll() is not None:
            raise RuntimeError("The macOS application exited before opening its URL listener")
        sockets = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", str(app.pid), "-U", "-Fn"],
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
        )
        if any(name.startswith("n/") and name.endswith("/ipc_url") for name in sockets.stdout.splitlines()):
            return
        time.sleep(0.25)
    raise RuntimeError("The macOS application did not open its URL listener")


def main(binary):
    with tempfile.TemporaryDirectory(prefix="rd119-macos-") as directory:
        server = profile(Path(directory) / "server", SERVER_ID)
        client = profile(Path(directory) / "client", CLIENT_ID)
        if read_id(binary, client) != CLIENT_ID:
            raise RuntimeError("The separate macOS client profile did not load")

        app = subprocess.Popen([binary], env=server, start_new_session=True)
        try:
            check_live_response(binary, client, app)
            print("PASS: the macOS client read the running application's test ID")
            check_url_handoff(binary, server, app)
            print("PASS: the original macOS process opened the forwarded test target")
        finally:
            with suppress(ProcessLookupError):
                os.killpg(app.pid, signal.SIGTERM)
            app.wait(timeout=COMMAND_TIMEOUT)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: macos_app.py PATH_TO_RUSTDESK")
    main(Path(sys.argv[1]).resolve(strict=True))
