#!/usr/bin/env bash
set -euo pipefail

share=/mnt/pr118
export XDG_CURRENT_DESKTOP=COSMIC XDG_SESSION_TYPE=wayland
if [[ ${1:-} == session ]]; then
    exec env COSMIC_BACKEND=kms LIBSEAT_BACKEND=logind cosmic-comp > "$share/guest-cosmic.log" 2>&1
fi

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export XDG_CONFIG_HOME="$HOME/pr118-cosmic/config" GDK_BACKEND=wayland
export RUSTDESK_FORCED_DISPLAY_SERVER=wayland
bundle="$HOME/pr118-cosmic/package"

install_cosmic() {
    local archive=https://apt.pop-os.org/release/pool/noble
    local compositor=cosmic-comp/aef7e8ba4867202633d7aff5654893a368cf7c0c
    local portal=xdg-desktop-portal-cosmic/e046d1f29669e24d76fa7042e88e91dca8cdb782
    local packages
    packages=$(mktemp -d)
    curl -fsSL --retry 3 "$archive/$compositor/cosmic-comp_0.1~1796756579~24.04~aef7e8b_amd64.deb" \
        -o "$packages/compositor.deb"
    curl -fsSL --retry 3 "$archive/$portal/xdg-desktop-portal-cosmic_1.12.0~1795559822~24.04~e046d1f_amd64.deb" \
        -o "$packages/portal.deb"
    # SHA256 values from the signed System76 Noble release index.
    (cd "$packages" && sha256sum -c <<'EOF'
94ac436a9e04465c9b62d23f920b2f603986ccb308f321b309bccfc4aaaf0717  compositor.deb
ddf86724552c1ab683fcebcdde0652a524d5b256d4986148d0c7506e09b6c566  portal.deb
EOF
    )
    chmod 755 "$packages"
    sudo apt-get update -qq
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        "$packages/compositor.deb" "$packages/portal.deb" gdm3 gnome-session gnome-shell \
        pipewire wireplumber dbus-x11 python3-gi gir1.2-gtk-3.0 libgl1-mesa-dri
    sudo apt-get -y -qq satisfy "$(dpkg-deb -f "$share/rustdesk.deb" Depends)"
    dpkg-query -W cosmic-comp xdg-desktop-portal-cosmic
}

start_session() {
    sudo install -m 755 "$share/cosmic_guest.sh" /usr/local/bin/pr118-cosmic-session
    sudo tee /usr/share/wayland-sessions/pr118-cosmic.desktop >/dev/null <<'EOF'
[Desktop Entry]
Name=COSMIC E2E
Exec=/usr/local/bin/pr118-cosmic-session session
Type=Application
DesktopNames=COSMIC
EOF
    sudo tee /etc/gdm3/custom.conf >/dev/null <<'EOF'
[daemon]
WaylandEnable=true
AutomaticLoginEnable=true
AutomaticLogin=e2e
DefaultSession=pr118-cosmic.desktop
EOF
    sudo install -d /var/lib/AccountsService/users
    sudo tee /var/lib/AccountsService/users/e2e >/dev/null <<'EOF'
[User]
Session=pr118-cosmic
XSession=pr118-cosmic
SystemAccount=false
EOF
    sudo systemctl restart accounts-daemon gdm3
}

wait_for_session() {
    for attempt in {1..45}; do
        if pgrep -u "$(id -u)" -x cosmic-comp >/dev/null; then
            local socket
            for socket in "$XDG_RUNTIME_DIR"/wayland-[0-9]*; do
                if [[ -S "$socket" ]]; then
                    export WAYLAND_DISPLAY="${socket##*/}"
                    return
                fi
            done
        fi
        sleep 1
    done
    cat "$share/guest-cosmic.log" >&2
    echo 'The native COSMIC compositor did not start' >&2
    return 1
}

start_host() {
    dbus-update-activation-environment --systemd XDG_CURRENT_DESKTOP XDG_SESSION_TYPE WAYLAND_DISPLAY
    systemctl --user start pipewire.socket wireplumber.service
    test -S "$XDG_RUNTIME_DIR/pipewire-0"
    systemctl --user restart xdg-desktop-portal.service
    gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop \
        --method org.freedesktop.DBus.Properties.Get org.freedesktop.portal.RemoteDesktop version
    gdbus wait --session --timeout 15 org.freedesktop.impl.portal.desktop.cosmic
    nohup journalctl --user --no-pager -f -u xdg-desktop-portal.service \
        -u xdg-desktop-portal-cosmic.service -u pipewire.service \
        > "$share/guest-cosmic-services.log" 2>&1 </dev/null &
    mkdir -p "$bundle"
    dpkg-deb -x "$share/rustdesk.deb" "$bundle"
    export LD_LIBRARY_PATH="$bundle/usr/share/rustdesk/lib"
    nohup /usr/bin/python3 "$share/portal_probe.py" observe "$share/portal-axis.jsonl" \
        > "$share/guest-portal.log" 2>&1 </dev/null &
    nohup /usr/bin/python3 "$share/portable.py" "$bundle" "$share/password" "$share/position" \
        > "$share/guest-target.log" 2>&1 </dev/null &
    for attempt in {1..30}; do
        if [[ -s "$share/position" ]]; then return; fi
        sleep 1
    done
    echo 'The COSMIC portable RustDesk host did not expose the scroll target' >&2
    return 1
}

install_cosmic
start_session
wait_for_session
start_host
