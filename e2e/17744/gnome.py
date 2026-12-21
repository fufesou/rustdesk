"""Reproduce GDM logout with the QEMU console only. RustDesk service installed without a remote connection."""
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from wayland_consent import qmp, virtual_console

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]


def guest(phase):
    subprocess.run(SSH + ["bash /mnt/pr118/guest_desktop.sh", phase], check=True, timeout=200)


def type_local(stream, text):
    for key in [*text, "ret"]:
        qmp(stream, "send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": 65})
        time.sleep(0.14)


def center_range(pixels, width, height):
    left, right = width * 3 // 10, width * 7 // 10
    center = b"".join(pixels[(y * width + left) * 3:(y * width + right) * 3]
                      for y in range(height // 4, height * 3 // 4))
    return min(center), max(center)


def local_console():
    with tempfile.TemporaryDirectory(dir=GUEST) as folder:
        image = Path(folder) / "greeter.ppm"
        with virtual_console(GUEST / "monitor") as console:
            qmp(console, "screendump", filename=str(image))
        magic, size, depth, pixels = image.read_bytes().split(b"\n", 3)
        assert magic == b"P6" and depth == b"255"
        width, height = map(int, size.split())
        assert len(pixels) == width * height * 3
        return center_range(pixels, width, height)


def display_status():
    command = """set -eu
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    vt=$(loginctl show-session "$sid" -p VTNr --value)
    if [[ $(cat /sys/class/tty/tty0/active) == tty$vt ]]; then echo "GDM active VT matches"; else echo "GDM active VT differs"; fi
    for output in /sys/class/drm/card*-*/dpms; do
        [[ -r $output ]] && echo "GDM DPMS: $(cat "$output")"
    done
    loginctl show-session "$sid" -p Type -p Class -p State -p Active -p LockedHint
    """
    subprocess.run(SSH + [command], check=True, timeout=10)


def check_prompt():
    deadline = time.monotonic() + 45
    while True:
        local = local_console()
        print(f"GDM center before local input: console={local}")
        if local[1] >= 32:
            return
        if time.monotonic() >= deadline:
            display_status()
            raise TimeoutError("Local GDM console remained black before input with no remote connection")
        time.sleep(2)


def main():
    password = secrets.token_hex(10)
    subprocess.run(SSH + ["sudo chpasswd"], input=f"rdtester:{password}\n",
                   text=True, check=True, timeout=15)
    cycles = int(os.environ["CYCLES"])
    for cycle in range(1, cycles + 1):
        print(f"GDM login and desktop check {cycle}/{cycles}")
        guest("greeter")
        time.sleep(4)
        check_prompt()
        with virtual_console(GUEST / "monitor") as stream:
            type_local(stream, "rdtester")
            time.sleep(3)
            type_local(stream, password)
        guest("user")
        print("PASS: GDM accepted a local login with no remote connection")
        guest("target")
        time.sleep(6)
        if cycle < cycles:
            guest("logout")
            print("Requested local GNOME logout with no remote connection")
    print(f"PASS: {cycles} native GDM logins with no remote connection")


if __name__ == "__main__":
    main()
