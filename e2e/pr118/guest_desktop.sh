#!/usr/bin/env bash
set -euo pipefail

share=/mnt/pr118
mode=$1
desktop=$2
export XDG_SESSION_TYPE="$desktop"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"

install_x11() {
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        lightdm lightdm-gtk-greeter openbox xserver-xorg xserver-xorg-input-libinput x11-utils xinput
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

install_wayland() {
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        gdm3 gnome-session gnome-shell xdg-desktop-portal-gnome pipewire wireplumber \
        x11-utils at-spi2-core gir1.2-atspi-2.0
    sudo tee /etc/gdm3/custom.conf >/dev/null <<'EOF'
[daemon]
WaylandEnable=true
AutomaticLoginEnable=true
AutomaticLogin=e2e
DefaultSession=gnome.desktop
EOF
    sudo systemctl enable gdm3
    sudo systemctl restart gdm3
}

prepare_screen_cast() {
    systemctl --user start pipewire.socket wireplumber.service
    test -S "$XDG_RUNTIME_DIR/pipewire-0"
    gsettings set org.gnome.desktop.interface toolkit-accessibility true
    export GTK_A11Y=atspi
    dbus-update-activation-environment --systemd GTK_A11Y
    nohup /usr/bin/python3 "$share/portal_probe.py" approve-screen "$share/portal-approved" \
        > "$share/guest-consent.log" 2>&1 </dev/null &
}

wait_for_desktop() {
    for attempt in {1..40}; do
        session=$(loginctl list-sessions --no-legend | awk '$3 == "e2e" && $4 == "seat0" { print $1; exit }')
        if [[ -n "$session" && $(loginctl show-session "$session" -p Type --value) == "$desktop" ]] \
            && select_display >/dev/null 2>&1; then
            return
        fi
        sleep 1
    done
    echo "The dedicated guest did not start a native $desktop logind session" >&2
    return 1
}

select_display() {
    if [[ "$desktop" == x11 ]]; then
        export DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" GDK_BACKEND=x11
        xdpyinfo >/dev/null
        return
    fi
    sockets=("$XDG_RUNTIME_DIR"/wayland-[0-9]*)
    for socket in "${sockets[@]}"; do
        if [[ -S "$socket" ]]; then
            export WAYLAND_DISPLAY="${socket##*/}" GDK_BACKEND=wayland
            # Starting Xwayland during login changes the display seen by the service.
            local desktop_env x_display x_auth
            desktop_env=$(systemctl --user show-environment)
            x_display=$(sed -n 's/^DISPLAY=//p' <<< "$desktop_env")
            x_auth=$(sed -n 's/^XAUTHORITY=//p' <<< "$desktop_env")
            [[ -n "$x_display" && -f "$x_auth" ]] || return 1
            DISPLAY="$x_display" XAUTHORITY="$x_auth" xdpyinfo >/dev/null || return 1
            return
        fi
    done
    echo 'The Wayland session did not create a compositor socket' >&2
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

sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    dbus-x11 python3-gi gir1.2-gtk-3.0 python3-evdev libinput-tools libayatana-appindicator3-1
case "$desktop" in
    x11) install_x11 ;;
    wayland) install_wayland ;;
    *) echo "Unknown guest desktop: $desktop" >&2; exit 1 ;;
esac
wait_for_desktop
if [[ "$desktop" == wayland ]]; then prepare_screen_cast; fi
install_rustdesk
nohup /usr/bin/python3 "$share/portable.py" --target-only "$share/position" \
    > "$share/guest-target.log" 2>&1 </dev/null &
if [[ "$desktop" == wayland ]]; then
    nohup /usr/bin/python3 "$share/wheel_probe.py" observe-mouse "$share" \
        > "$share/guest-mouse.log" 2>&1 </dev/null &
fi
if [[ "$mode" == high-resolution ]]; then
    nohup /usr/bin/python3 "$share/wheel_probe.py" observe "$share" \
        > "$share/guest-wheel.log" 2>&1 </dev/null &
fi
wait_for_target
printf 'guest=%s\nguest_kernel=%s\nbackend=installed %s + libinput\n' \
    "$(lsb_release -ds)" "$(uname -r)" "$desktop"
