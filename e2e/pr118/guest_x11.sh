#!/usr/bin/env bash
set -euo pipefail

share=/mnt/pr118
mode=$1
export DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" XDG_SESSION_TYPE=x11
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"

install_desktop() {
    sudo apt-get update -qq
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        lightdm lightdm-gtk-greeter openbox xserver-xorg xserver-xorg-input-libinput \
        x11-utils xinput dbus-x11 python3-gi gir1.2-gtk-3.0 python3-evdev libayatana-appindicator3-1
    sudo install -d /etc/lightdm/lightdm.conf.d
    sudo tee /etc/lightdm/lightdm.conf.d/90-pr118.conf >/dev/null <<'EOF'
[Seat:*]
greeter-session=lightdm-gtk-greeter
user-session=openbox
autologin-user=e2e
autologin-user-timeout=0
autologin-session=openbox
EOF
    sudo systemctl enable lightdm
    sudo systemctl restart lightdm
}

wait_for_x11() {
    for attempt in {1..40}; do
        session=$(loginctl list-sessions --no-legend | awk '$3 == "e2e" && $4 == "seat0" { print $1; exit }')
        if [[ -n "$session" ]] && [[ $(loginctl show-session "$session" -p Type --value) == x11 ]] \
            && xdpyinfo >/dev/null 2>&1; then
            return
        fi
        sleep 1
    done
    echo 'The dedicated guest did not start a native Xorg logind session' >&2
    return 1
}

install_rustdesk() {
    config="$HOME/.config/rustdesk"
    install -d -m 700 "$config"
    printf "password = '%s'\n" "$(cat "$share/password")" > "$config/RustDesk.toml"
    cat > "$config/RustDesk2.toml" <<'EOF'
[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
approve-mode = 'password'
verification-method = 'use-permanent-password'
EOF
    sudo modprobe uinput
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$share/rustdesk.deb"
    systemctl is-active --quiet rustdesk
}

wait_for_target() {
    for attempt in {1..30}; do
        if [[ -s "$share/position" ]] && ss -Htl '( sport = :21118 )' | awk 'END {exit NR == 0}'; then
            return
        fi
        sleep 1
    done
    echo 'The installed RustDesk guest did not expose the scroll target and direct port' >&2
    return 1
}

install_desktop
wait_for_x11
install_rustdesk
nohup /usr/bin/python3 "$share/portable.py" --target-only "$share/position" \
    > "$share/guest-target.log" 2>&1 </dev/null &
if [[ "$mode" == high-resolution ]]; then
    nohup /usr/bin/python3 "$share/wheel_probe.py" observe "$share" \
        > "$share/guest-wheel.log" 2>&1 </dev/null &
fi
wait_for_target
printf 'guest=%s\nguest_kernel=%s\nbackend=installed Xorg + libinput\n' \
    "$(lsb_release -ds)" "$(uname -r)"
