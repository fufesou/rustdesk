# Adapted from the same-user main IPC fixture in e2e/pr117.
import os
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path


SERVER_ID = "73100421"
CLIENT_ID = "84215097"
COMMAND_TIMEOUT = 10
SERVER_START_TIMEOUT = 25
POLL_INTERVAL = 0.5


def profile_env(profile, test_id):
    config = profile / "rustdesk"
    config.mkdir(parents=True)
    (config / "RustDesk.toml").write_text(f'id = "{test_id}"\n', encoding="utf-8")
    (config / "RustDesk2.toml").write_text(
        '[options]\ncustom-rendezvous-server = "127.0.0.1"\nstop-service = "Y"\n',
        encoding="utf-8",
    )
    return {**os.environ, "XDG_CONFIG_HOME": str(profile)}


def read_id(binary, env):
    result = subprocess.run(
        [binary, "--get-id"],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
        timeout=COMMAND_TIMEOUT,
    )
    return result.stdout.strip()


def check_live_response(binary, client_env, server):
    deadline = time.monotonic() + SERVER_START_TIMEOUT
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"RustDesk server exited with status {server.returncode}")
        reply = read_id(binary, client_env)
        if reply == SERVER_ID:
            return
        if reply != CLIENT_ID:
            raise RuntimeError("RustDesk client returned an unexpected ID")
        time.sleep(POLL_INTERVAL)
    raise RuntimeError("Main IPC did not return the live server's test ID")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: main_ipc.py PATH_TO_RUSTDESK")
    binary = Path(sys.argv[1]).resolve(strict=True)

    with tempfile.TemporaryDirectory(prefix="rd-main-ipc-") as directory:
        server_env = profile_env(Path(directory) / "server", SERVER_ID)
        client_env = profile_env(Path(directory) / "client", CLIENT_ID)
        # A different local ID makes a fallback read distinguishable from an IPC reply.
        if read_id(binary, client_env) != CLIENT_ID:
            raise RuntimeError("RustDesk client did not read its isolated test profile")

        server = subprocess.Popen(
            [binary, "--server"],
            env=server_env,
            start_new_session=True,
        )
        try:
            check_live_response(binary, client_env, server)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=COMMAND_TIMEOUT)

    print("RustDesk client read the live same-user server's test ID over main IPC")


if __name__ == "__main__":
    main()
