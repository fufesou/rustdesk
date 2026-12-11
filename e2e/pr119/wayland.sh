#!/usr/bin/env bash
set -euo pipefail

state=$(mktemp -d "$RUNNER_TEMP/pr119-wayland.XXXXXXXX")
out="$RUNNER_TEMP/pr119-wayland-evidence"
package=$1
fixture=$2
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
guest_share="$state/guest/share"
marker=pr119wayland
mkdir -m 700 "$state/scripts" "$state/controller"
cp "$fixture/"{boot_guest.sh,guest_desktop.sh,wheel_probe.py} "$state/scripts/"
cp "$scripts/wayland_target.py" "$state/scripts/portable.py"

guest() {
    ssh -i "$state/guest/key" -p 2222 -o BatchMode=yes -o ConnectTimeout=3 \
        -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$state/guest/known_hosts" \
        e2e@127.0.0.1 "$@"
}

finish() {
    if [[ -f "$state/guest/qemu.pid" ]]; then
        kill "$(cat "$state/guest/qemu.pid")" 2>/dev/null || true
    fi
}
trap finish EXIT

printf 'Phase: starting the dedicated Wayland guest\n'
PR118_BACKEND=installed-wayland bash "$state/scripts/boot_guest.sh" "$state/guest" "$package" legacy
guest 'pid=$(systemctl show rustdesk -p MainPID --value); test "$pid" -gt 0 && test "$(ps -o euid= -p "$pid" | xargs)" = 0'
printf 'PASS: installed service is running as root\n' | tee "$out/service.txt"

dpkg-deb -x "$package" "$state/package"
export PR119_APP="$state/package/usr/share/rustdesk/rustdesk"
export PR119_GUEST="$guest_share" PR119_MARKER="$marker"
export HOME="$state/controller" XDG_CONFIG_HOME="$state/controller/config"
export XDG_SESSION_TYPE=x11 LIBGL_ALWAYS_SOFTWARE=1
export LD_LIBRARY_PATH="$(dirname "$PR119_APP")/lib"
mkdir -m 700 "$HOME/runtime"
export XDG_RUNTIME_DIR="$HOME/runtime"

printf 'Phase: delivering input from the remote controller\n'
timeout 100s dbus-run-session -- xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' bash <<'EOF'
set -euo pipefail
openbox > "$HOME/openbox.log" 2>&1 &
desktop=$!
"$PR119_APP" --connect 127.0.0.1 --password "$(cat "$PR119_GUEST/password")" > "$HOME/remote.log" 2>&1 &
client=$!
trap 'kill "$client" "$desktop" 2>/dev/null || true' EXIT
window=$(timeout 25s xdotool search --sync --onlyvisible --name '127\.0\.0\.1' | sed -n '1p')
xdotool windowactivate --sync "$window"
for attempt in {1..20}; do
    before=$(cat "$PR119_GUEST/position")
    target_x=$((320 + 80 * (attempt % 2)))
    xdotool mousemove --window "$window" 180 160 sleep 0.2 \
        mousemove --window "$window" "$target_x" 240 sleep 0.2 click 1
    xdotool key --clearmodifiers ctrl+a
    xdotool type --clearmodifiers "$PR119_MARKER"
    sleep 0.5
    after=$(cat "$PR119_GUEST/position")
    if [[ "$after" != ready && "$after" != "$before" ]] &&
        grep -Fqx "$PR119_MARKER" "$PR119_GUEST/keyboard" 2>/dev/null; then
        printf 'PASS: controlled Wayland window received exact keys and pointer movement\n'
        exit 0
    fi
done
echo 'The controlled Wayland window did not record both inputs' >&2
exit 1
EOF

guest 'for kind in keyboard mouse; do
    message="UInput $kind created"
    sudo grep -rFqs -- "$message" /root/.local/share/logs/RustDesk "$HOME/.local/share/logs/RustDesk" ||
        sudo journalctl -u rustdesk -b --no-pager | grep -F "$message" >/dev/null || exit 1
    printf "PASS: %s\n" "$message"
done' | tee "$out/input.txt"
printf 'PASS: controlled Wayland window received exact keys and pointer movement\n' >> "$out/input.txt"
