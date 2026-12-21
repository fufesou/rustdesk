"""Isolate the effects of remote greeter and desktop connections on GDM 46."""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from capture import verify_capture
from controller import HOST, PORT, Session, decode_frame, proto
from wayland_consent import qmp, virtual_console

GUEST = Path(os.environ["RUNNER_TEMP"]) / "guest"
SSH = [
    "ssh", "-i", str(GUEST / "key"), "-p", "2222", "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={GUEST / 'known_hosts'}", "e2e@127.0.0.1",
]
BLACK_LIMIT = 32
GREETER_TIMEOUT = 75


def guest(phase):
    subprocess.run(SSH + ["bash /mnt/pr118/guest_desktop.sh", phase], check=True, timeout=200)


def connect(sock):
    sock.settimeout(20)
    sock.connect((HOST, PORT))
    session = Session(sock)
    display = session.login()
    session.wait_for("first video frame", lambda msg: msg.HasField("video_frame"))
    verify_capture(GUEST / "monitor", "drm")
    return session, display


def type_local(stream, text):
    for key in [*text, "ret"]:
        qmp(stream, "send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": 65})
        time.sleep(0.14)


def center_range(pixels, width, height):
    left, right = width * 3 // 10, width * 7 // 10
    center = b"".join(pixels[(y * width + left) * 3:(y * width + right) * 3]
                      for y in range(height // 4, height * 3 // 4))
    return min(center), max(center)


def local_console(*, detail=False):
    with tempfile.TemporaryDirectory(dir=GUEST) as folder:
        image = Path(folder) / "greeter.ppm"
        with virtual_console(GUEST / "monitor") as console:
            qmp(console, "screendump", filename=str(image))
        magic, size, depth, pixels = image.read_bytes().split(b"\n", 3)
        assert magic == b"P6" and depth == b"255"
        width, height = map(int, size.split())
        assert len(pixels) == width * height * 3
        if detail:
            print("GDM display probe: entire frame range", min(pixels), max(pixels))
        return center_range(pixels, width, height)


def display_status():
    command = """set -eu
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    vt=$(loginctl show-session "$sid" -p VTNr --value)
    if [[ $(cat /sys/class/tty/tty0/active) == tty$vt ]]; then echo "GDM active VT matches"; else echo "GDM active VT differs"; fi
    for output in /sys/class/drm/card*-*/dpms; do
        [[ -r $output ]] && echo "GDM DPMS: $(cat "$output")"
    done
    loginctl show-session "$sid" -p Type -p Class -p State -p Active -p LockedHint -p IdleHint
    echo "GDM shell states:"
    ps -u gdm -C gnome-shell -o comm=,stat= | awk '$1=="gnome-shell" {print "GDM shell state:", $2}'
    sudo journalctl -b --since "120 seconds ago" -o cat --no-pager |
        awk 'match($0, /Failed to post KMS update|Page flip timed out|Failed to apply DRM|Failed to set power save|Failed to set mode|Failed to open gpu|Failed to create backend|Session never registered|Failed to initialize renderer|gnome-shell crashed|Failed to start GNOME|Failed to create framebuffer|Failed to lock front buffer|Failed to acquire modesetting|No GPUs found|JS ERROR|NoReply|Failed to register|[Tt]imed out|GNOME Shell started|Failed to connect to bus|Failed to activate service|Failed to start gdm|Failed to activate session|Failed to switch VT/) {print "GDM display event:", substr($0,RSTART,RLENGTH)}' | sort | uniq -c
    """
    subprocess.run(SSH + [command], check=True, timeout=10)


def switch_guest_vt():
    command = """set -eu
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    test "$(loginctl show-session "$sid" -p Class --value)" = greeter
    vt=$(loginctl show-session "$sid" -p VTNr --value)
    test "$vt" -gt 0
    test "$vt" -ne 6
    sudo chvt 6
    sleep 2
    test "$(cat /sys/class/tty/tty0/active)" = tty6
    sudo chvt "$vt"
    test "$(cat /sys/class/tty/tty0/active)" = tty"$vt"
    """
    subprocess.run(SSH + [command], check=True, timeout=20)
    time.sleep(6)
    print("GDM center after switching away and back:", local_console(detail=True))


def diagnose_black_console():
    local_console(detail=True)
    display_status()
    probe = Path(__file__).with_name("gdm_state.py").read_bytes()
    result = subprocess.run(SSH + ["sudo -u gdm python3 -"], input=probe, timeout=18)
    if result.returncode:
        print("GDM display probe: unavailable, exit", result.returncode)
    subprocess.run(SSH + ["sudo python3 - journal"], input=probe, check=True, timeout=16)
    with virtual_console(GUEST / "monitor") as stream:
        qmp(stream, "send-key", keys=[{"type": "qcode", "data": "shift"}])
    time.sleep(4)
    print("GDM center after diagnostic local Shift:", local_console())
    # Stop only in the failed disposable guest, after recording the real failure.
    subprocess.run(SSH + ["sudo systemctl stop rustdesk"], check=True, timeout=30)
    time.sleep(8)
    print("GDM center after stopping RustDesk:", local_console())
    switch_guest_vt()


class BlankGreeter(TimeoutError):
    pass


def check_local_greeter():
    start = time.monotonic()
    while True:
        local = local_console()
        elapsed = round(time.monotonic() - start, 1)
        print(f"GDM center before connection at {elapsed}s: console={local}")
        if local[1] >= BLACK_LIMIT:
            return
        if elapsed >= GREETER_TIMEOUT:
            raise BlankGreeter("GDM console stayed black before any input or remote connection")
        time.sleep(2)


def check_marker(session, display):
    # The connection manager can cover the center. Require a large area of the GTK window.
    def matches(message):
        if not message.HasField("video_frame"):
            return False
        for frame in message.video_frame.vp8s.frames:
            if frame.key:
                pixels = decode_frame(frame.data, display, "scale=32:24:flags=area")
                colors = list(zip(pixels[0::3], pixels[1::3], pixels[2::3]))
                purple = sum(min(r, b) > 140 and g < 85 for r, g, b in colors)
                if purple > len(colors) // 3:
                    return True
                time.sleep(0.6)
                session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
        return False

    session.send(proto.Message(misc=proto.Misc(refresh_video=True)))
    session.wait_for("exact GTK text", matches)


def local_login(password):
    time.sleep(4)
    with virtual_console(GUEST / "monitor") as stream:
        type_local(stream, "rdtester")
        time.sleep(3)
        type_local(stream, password)
    guest("user")
    print("PASS: GDM accepted the local keyboard login")


def require_entry_state(expected):
    assert expected in ("focused", "matched")
    command = f'sudo grep -qx {expected} "/run/user/$(id -u rdtester)/legacy-entry-state"'
    subprocess.run(SSH + [command], check=True, timeout=10)


def local_desktop():
    with virtual_console(GUEST / "monitor") as stream:
        qmp(stream, "send-key", keys=[{"type": "qcode", "data": "esc"}])
    time.sleep(1)
    guest("target")
    require_entry_state("focused")
    # QEMU physical key positions for -/yz@ on the configured German keyboard.
    with virtual_console(GUEST / "monitor") as stream:
        for chord in (("slash",), ("shift", "7"), ("z",), ("y",), ("alt_r", "q")):
            keys = [{"type": "qcode", "data": key} for key in chord]
            qmp(stream, "send-key", keys=keys, **{"hold-time": 65})
            time.sleep(0.18)
    time.sleep(1)
    require_entry_state("matched")
    print("PASS: GNOME Wayland received the exact local text -/yz@")


def verify_guest(mode):
    command = """set -eu
    for device in /sys/class/drm/card[0-9]/device/driver; do
        driver=$(basename "$(readlink -f "$device")")
        case $driver in
            virtio_gpu|bochs|bochs-drm|bochs_drm) echo "GDM display probe: driver $driver" ;;
            *) echo "GDM display probe: other DRM driver" ;;
        esac
    done
    """
    if mode == "no-inhibit":
        command += """sudo grep -Fxq "keep-awake-during-incoming-sessions = 'N'" /home/rdtester/.config/rustdesk/RustDesk2.toml
        echo "GDM display probe: desktop wake lock disabled by configuration"
        """
    if mode == "no-wake":
        command += """sudo grep -Fxq "enable-drm-display-wake = 'N'" /root/.config/rustdesk/RustDesk2.toml
        echo "GDM display probe: DRM wake disabled by configuration"
        """
    subprocess.run(SSH + [command], check=True, timeout=10)


def logout_while_paused():
    stop = "sudo systemctl kill --kill-whom=main --signal=STOP rustdesk"
    resume = "sudo systemctl kill --kill-whom=main --signal=CONT rustdesk"
    command = """set -eu
    for attempt in {1..75}; do
        sid=$(loginctl show-seat seat0 -p ActiveSession --value)
        if [[ -n $sid && $(loginctl show-session "$sid" -p Class --value) == greeter ]] &&
            [[ $(loginctl show-session "$sid" -p Type --value) == wayland ]] &&
            pgrep -x -u gdm gnome-shell >/dev/null; then
            sleep 10
            pid=$(systemctl show rustdesk -p MainPID --value)
            test "$(ps -p "$pid" -o state= | xargs)" = T
            test -z "$(sudo ss -Hltn '( sport = :21118 )')"
            echo "GDM display probe: greeter active while main process remains paused"
            exit 0
        fi
        sleep 1
    done
    echo "Missing active Wayland greeter with service paused" >&2
    exit 1
    """
    subprocess.run(SSH + [stop], check=True, timeout=10)
    try:
        guest("logout")
        print("Requested GNOME logout with the service main process paused")
        subprocess.run(SSH + [command], check=True, timeout=110)
        check_local_greeter()
    finally:
        subprocess.run(SSH + [resume], check=True, timeout=10)
        print("GDM display probe: resumed service main process")


def check_desktop(mode, last):
    with socket.socket() as sock:
        session, display = connect(sock)
        local_desktop()
        check_marker(session, display)
        guest("matched")
        print("PASS: remote and guest GTK markers both verified")
        session.disconnect()
    if last:
        return
    if mode == "pause":
        logout_while_paused()
    else:
        guest("logout")
        print("Requested GNOME logout after disconnect with RustDesk running")
    guest("greeter")


def main():
    mode = os.environ["REMOTE"]
    assert mode in ("view", "pause", "no-inhibit", "no-wake")
    os.environ["RD_E2E_PASSWORD"] = (GUEST / "share/password").read_text().strip()
    print(f"GDM scenario: {mode}, QEMU keyboard login, RustDesk desktop")
    password = secrets.token_hex(10)
    subprocess.run(SSH + ["sudo chpasswd"], input=f"rdtester:{password}\n",
                   text=True, check=True, timeout=15)
    cycles = int(os.environ["CYCLES"])
    guest("greeter")
    verify_guest(mode)
    for cycle in range(1, cycles + 1):
        print(f"GDM login and desktop check {cycle}/{cycles}")
        check_local_greeter()
        if cycle == 1:
            probe = Path(__file__).with_name("gdm_state.py").read_bytes()
            subprocess.run(SSH + ["sudo python3 - current"], input=probe, check=True, timeout=16)
        local_login(password)
        check_desktop(mode, cycle == cycles)
    print(f"PASS: {cycles} native GDM logins with desktop mode {mode}")


if __name__ == "__main__":
    try:
        main()
    except BlankGreeter:
        diagnose_black_console()
        raise
