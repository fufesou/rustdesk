#!/usr/bin/env bash
set -euo pipefail

state=$(mktemp -d "$RUNNER_TEMP/pr119-wayland.XXXXXXXX")
out="$RUNNER_TEMP/pr119-wayland-evidence"
package=$1
fixture=$2
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
guest_share="$state/guest/share"
mkdir -m 700 "$state/scripts"
cp "$fixture/"{boot_guest.sh,guest_desktop.sh,wheel_probe.py} "$state/scripts/"
cp "$scripts/wayland_target.py" "$state/scripts/portable.py"

guest() {
    ssh -i "$state/guest/key" -p 2222 -o BatchMode=yes -o ConnectTimeout=3 \
        -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$state/guest/known_hosts" \
        e2e@127.0.0.1 "$@"
}

finish() {
    local status=$?
    if [[ -f "$state/guest/qemu.pid" ]]; then
        if (( status != 0 )); then
            guest 'sudo journalctl -u rustdesk -b --no-pager -n 150;
                sudo sh -c "tail -n 80 /root/.local/share/logs/RustDesk/*/*.log" 2>/dev/null;
                tail -n 80 "$HOME"/.local/share/logs/RustDesk/*/*.log 2>/dev/null' 2>/dev/null |
                grep -Eio 'UInput (keyboard|mouse) created|permission denied|panicked at [a-z0-9_./:-]+|memory allocation of [0-9]+ bytes failed|segmentation fault|status=[0-9]+/[a-z]+|failed to [a-z]+ (the )?(portal|display|pipewire|socket)|connection reset|session terminated' |
                sort -u | tee "$out/diagnostics.txt" || true
        fi
        kill "$(cat "$state/guest/qemu.pid")" 2>/dev/null || true
    fi
}
trap finish EXIT

printf 'Phase: starting the dedicated Wayland guest\n'
PR118_BACKEND=installed-wayland bash "$state/scripts/boot_guest.sh" "$state/guest" "$package" legacy
guest 'pid=$(systemctl show rustdesk -p MainPID --value); test "$pid" -gt 0 && test "$(ps -o euid= -p "$pid" | xargs)" = 0'
printf 'PASS: installed service is running as root\n' | tee "$out/service.txt"

printf 'Phase: delivering authenticated remote input\n'
timeout 90s python3 "$scripts/wayland_controller.py" "$guest_share" | tee "$out/remote-input.txt"

guest 'for kind in keyboard mouse; do
    message="UInput $kind created"
    if ! sudo grep -rFqs -- "$message" /root/.local/share/logs/RustDesk "$HOME/.local/share/logs/RustDesk" &&
        ! sudo journalctl -u rustdesk -b --no-pager | grep -F "$message" >/dev/null; then
        printf "Missing service diagnostic: %s\n" "$message" >&2
        exit 1
    fi
    printf "PASS: %s\n" "$message"
done' | tee "$out/input.txt"
