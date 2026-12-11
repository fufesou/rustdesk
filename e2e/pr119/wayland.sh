#!/usr/bin/env bash
set -euo pipefail

state=$(mktemp -d "$RUNNER_TEMP/pr119-wayland.XXXXXXXX")
out="$RUNNER_TEMP/pr119-wayland-evidence"
package=$1
fixture=$2
capture=$RD_WAYLAND_CAPTURE
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
guest_share="$state/guest/share"
mkdir -m 700 "$state/scripts"
cp "$fixture/"{boot_guest.sh,guest_desktop.sh,wheel_probe.py} "$state/scripts/"
cp "$scripts/wayland_target.py" "$state/scripts/portable.py"
# The test's private console handles screen-sharing consent and initial pointer placement.
sed -i 's|-vga virtio|-vga virtio -device qemu-xhci -device usb-tablet -qmp "unix:$state/consent-monitor,server=on,wait=off"|' \
    "$state/scripts/boot_guest.sh"
# The Noble guest's portal crashed after Start for both application builds.
sed -i 's/^image=noble-/image=resolute-/; s|cloud-images.ubuntu.com/noble/current|cloud-images.ubuntu.com/resolute/current|' \
    "$state/scripts/boot_guest.sh"

enable_drm_capture() {
    local setup="$state/scripts/guest_desktop.sh"
    sed -i "/^direct-server = /a allow-drm-capture = 'Y'" "$setup"
    sed -i '/sudo modprobe uinput/a\    sudo install -d -m 700 /root/.config/rustdesk\n    sudo install -m 600 "$config/RustDesk2.toml" /root/.config/rustdesk/RustDesk2.toml' "$setup"
}

case "$capture" in
    drm) enable_drm_capture ;;
    portal) ;;
    *) printf 'Unknown Wayland capture backend: %s\n' "$capture" >&2; exit 1 ;;
esac

guest() {
    ssh -i "$state/guest/key" -p 2222 -o BatchMode=yes -o ConnectTimeout=3 \
        -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$state/guest/known_hosts" \
        e2e@127.0.0.1 "$@"
}

desktop_processes() {
    guest 'systemctl show rustdesk -p ActiveState -p Result;
        if sudo ss -Hlpt "( sport = :21118 )" | grep -Fq "\"rustdesk\""; then
            printf "RustDesk direct listener: present\n"
        else
            printf "RustDesk direct listener: absent\n"
        fi'
}

wait_for_desktop_server() {
    guest 'set -e
        session=$(loginctl list-sessions --no-legend | awk '\''$3 == "e2e" && $4 == "seat0" {print $1; exit}'\'')
        test -n "$session"
        test "$(loginctl show-session "$session" -p Type --value)" = wayland
        last=""
        stable=0
        for attempt in {1..20}; do
            listener=$(sudo ss -Hlpt "( sport = :21118 )" |
                sed -nE "s/.*\"rustdesk\",pid=([0-9]+).*/\1/p" | head -n 1)
            if [[ -n "$listener" && $(loginctl show-session "$session" -p Active --value) == yes ]] &&
                [[ $(ps -o euid= -p "$listener" | xargs) == "$(id -u)" ]]; then
                if [[ "$listener" == "$last" ]]; then
                    stable=$((stable + 1))
                    if (( stable == 4 )); then
                        printf "PASS: the active Wayland user owns the stable direct listener\n"
                        exit 0
                    fi
                fi
            else
                listener=""
            fi
            if [[ "$listener" != "$last" ]]; then stable=0; fi
            last=$listener
            sleep 1
        done
        printf "The direct listener did not stabilize in the active Wayland session\n" >&2
        exit 1'
}

observe_portal_calls() {
    guest bash -s <<'PORTAL_TRACE'
set -eu
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
command -v dbus-monitor >/dev/null
stdbuf -oL timeout 220s dbus-monitor --profile --session \
    "type='method_call',interface='org.freedesktop.portal.ScreenCast'" \
    "type='method_call',interface='org.freedesktop.portal.RemoteDesktop'" \
    "type='signal',interface='org.freedesktop.portal.Request',member='Response'" \
    </dev/null >"$XDG_RUNTIME_DIR/pr119-portal-calls" 2>&1 &
PORTAL_TRACE
}

finish() {
    local status=$?
    if [[ -f "$state/guest/qemu.pid" ]]; then
        if (( status != 0 )); then
            desktop_processes 2>/dev/null | tee "$out/processes-after-login.txt" || true
            guest 'cat "/run/user/$(id -u)/pr119-portal-calls"' 2>/dev/null |
                awk '$NF ~ /^(CreateSession|SelectDevices|SelectSources|Start|OpenPipeWireRemote|Response)$/ {print "Portal:", $NF}' |
                tee "$out/portal-calls.txt" || true
            guest 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"
                for unit in xdg-desktop-portal xdg-desktop-portal-gnome pipewire wireplumber; do
                    printf "%s: " "$unit"
                    systemctl --user is-active "$unit" || true
                done' 2>/dev/null | tee "$out/desktop-services.txt" || true
            guest 'sudo journalctl -k -b -o cat --since "1 minute ago" --no-pager |
                sed -nE "s/^([[:alnum:]_.-]+)\[[0-9]+\]: (segfault|trap).*/Faulting process: \1/p;
                    s/.*segfault at .* in ([[:alnum:]_.-]+)(\[[^]]*\])?.*/Faulting module: \1/p"' 2>/dev/null |
                sort -u | tee "$out/desktop-fault.txt" || true
            guest 'sudo journalctl -u rustdesk -b --no-pager -n 150;
                sudo journalctl -k -b --no-pager;
                sudo bash -c "tail -n 80 /root/.local/share/logs/RustDesk/{,*/}*.log" 2>/dev/null;
                tail -n 80 "$HOME"/.local/share/logs/RustDesk/{,*/}*.log 2>/dev/null' 2>/dev/null |
                grep -Eio 'UInput (keyboard|mouse) created|permission denied|panicked at [a-z0-9_./:-]+|memory allocation of [0-9]+ bytes failed|segmentation fault|segfault at|traps: |status=[0-9]+/[a-z]+|failed to [a-z]+ (the )?(portal|display|pipewire|socket)|connection reset|session terminated|fatal pipewire error|Wayland portal handshake failed|wl-stage:[a-z-]+:[a-z-]+|failed scrap|failed to get capturer display info|org\.freedesktop\.portal\.Error\.[a-z]+|restarting --server|restart server|ipc is occupied by another process|--server exited exit status: [0-9]+' |
                sort -u | tee "$out/diagnostics.txt" || true
        fi
        kill "$(cat "$state/guest/qemu.pid")" 2>/dev/null || true
    fi
}
trap finish EXIT

printf 'Phase: starting the dedicated Wayland guest\n'
# The capture pipeline needs the GStreamer source in addition to the PipeWire daemon.
sed -i '/gdm3 gnome-session gnome-shell/ s/$/ gstreamer1.0-tools/' \
    "$state/scripts/guest_desktop.sh"
PR118_BACKEND=installed-wayland bash "$state/scripts/boot_guest.sh" "$state/guest" "$package" legacy

verify_devices() {
    guest 'pid=$(systemctl show rustdesk -p MainPID --value); test "$pid" -gt 0 && test "$(ps -o euid= -p "$pid" | xargs)" = 0' ||
        return 1
    printf 'PASS: installed service is running as root\n'
    guest 'for kind in keyboard mouse; do
        message="UInput $kind created"
        if ! sudo grep -rFqs -- "$message" /root/.local/share/logs/RustDesk "$HOME/.local/share/logs/RustDesk" &&
            ! sudo journalctl -u rustdesk -b --no-pager | grep -F "$message" >/dev/null; then
            printf "Missing service diagnostic: %s\n" "$message" >&2
            exit 1
        fi
        printf "PASS: %s\n" "$message"
    done'
}

printf 'Phase: verifying root service and uinput devices\n'
status=0
if ! verify_devices 2>&1 | tee "$out/input.txt"; then
    printf 'FAIL: root service or uinput initialization\n'
    status=1
fi

printf 'Phase: preparing Wayland capture before waiting for the desktop listener\n'
if [[ "$capture" == portal ]] && ! guest 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"
    gst-inspect-1.0 pipewiresrc >/dev/null &&
        systemctl --user start pipewire.service wireplumber.service &&
        systemctl --user start xdg-desktop-portal-gnome.service xdg-desktop-portal.service &&
        systemctl --user is-active --quiet pipewire.service &&
        systemctl --user is-active --quiet wireplumber.service &&
        busctl --user get-property org.freedesktop.portal.Desktop /org/freedesktop/portal/desktop \
            org.freedesktop.portal.ScreenCast version'; then
    printf 'FAIL: the Wayland capture plugin, media services, or screen-cast portal are unavailable\n' |
        tee "$out/remote-input.txt"
    exit 1
fi

printf 'Phase: delivering authenticated remote input\n'
wait_for_desktop_server | tee "$out/session.txt"
desktop_processes | tee "$out/processes-before-login.txt"
if [[ "$capture" == portal ]]; then observe_portal_calls; fi
if ! PYTHONPATH="$fixture:$PYTHONPATH" timeout 260s \
    python3 "$scripts/wayland_controller.py" "$guest_share" "$state/guest/consent-monitor" "$capture" 2>&1 |
    tee "$out/remote-input.txt"; then
    printf 'FAIL: authenticated remote input was not delivered\n'
    status=1
fi
exit "$status"
