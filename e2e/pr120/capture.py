"""Check the installed guest's selected capture path while a frame is on screen."""

import subprocess

GUEST_TESTS = {
    "portal": 'grep -qw OpenPipeWireRemote "/run/user/$(id -u)/pr119-portal-calls"',
    "drm": "sudo ss -Hx state established | grep -F /ipc_drm >/dev/null",
}
GUEST_TIMEOUT = 15


def verify_capture(monitor, capture):
    state = monitor.parent
    guest = state / "guest"
    subprocess.run(
        [
            "ssh", "-i", str(guest / "key"), "-p", "2222",
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={guest / 'known_hosts'}",
            "e2e@127.0.0.1", GUEST_TESTS[capture],
        ],
        check=True,
        timeout=GUEST_TIMEOUT,
    )
    print(f"PASS: confirmed {capture} capture after the first video frame", flush=True)
