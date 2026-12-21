#!/usr/bin/env bash
set -euo pipefail
share=/mnt/pr118
layout=${3:?}
[[ $layout == de || $layout == us ]]
install_packages() {
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >"$HOME/packages.log"
}

wait_session() {
    local user=$1 class=$2 sid
    for attempt in {1..90}; do
        sid=$(loginctl show-seat seat0 -p ActiveSession --value)
        if [[ -n $sid && $(loginctl show-session "$sid" -p Name --value) == "$user" &&
              $(loginctl show-session "$sid" -p Type --value) == wayland &&
              $(loginctl show-session "$sid" -p Class --value) == "$class" ]]; then
            echo "PASS: active Wayland $class owned by $user"
            return
        fi
        sleep 1
    done
    echo "Missing active Wayland session for $user" >&2
    return 1
}

wait_listener() {
    local user=$1 pid
    for attempt in {1..75}; do
        pid=$(sudo ss -Hlpt '( sport = :21118 )' | sed -nE 's/.*"rustdesk",pid=([0-9]+).*/\1/p' | head -n1)
        if [[ -n $pid && $(ps -o euser= -p "$pid" | xargs) == "$user" ]]; then
            echo "$pid"
            return
        fi
        sleep 1
    done
    echo "Missing RustDesk listener for $user" >&2
    return 1
}

check_service() {
    local invocation
    invocation=$(systemctl show rustdesk -p InvocationID --value)
    [[ -n $invocation && $invocation == "$(cat "$HOME/service-invocation")" ]]
    echo "PASS: RustDesk service invocation unchanged"
}

plasma_session() {
    local runtime="/run/user/$(id -u plasma)"
    sudo -u plasma env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" "$@"
}

logout_plasma() {
    plasma_session gdbus call --session --dest org.kde.Shutdown --object-path /Shutdown --method org.kde.Shutdown.logout
    wait_session sddm greeter
}

check_plasma() {
    wait_session plasma user
    wait_listener plasma >/dev/null
    for attempt in {1..60}; do
        if pgrep -u plasma -x plasmashell >/dev/null &&
           plasma_session systemctl --user is-active --quiet plasma-workspace.target; then
            check_service
            echo "PASS: SDDM authenticated the disposable account and started Plasma Wayland"
            return
        fi
        sleep 1
    done
    echo "Missing active Plasma desktop after login" >&2
    return 1
}

check_greeter() {
    wait_session sddm greeter
    wait_listener sddm >/dev/null
    sleep 7
    wait_listener sddm >/dev/null
    pgrep -u sddm -f 'sddm-greeter.*--theme /usr/share/sddm/themes/breeze' >/dev/null
    if sudo journalctl -b --no-pager -o cat | grep -Ei 'failed to load theme|falling back to (the )?(default |embedded )?theme' >/dev/null; then
        echo "The Breeze theme failed to load" >&2
        return 1
    fi
    check_service
    echo "PASS: packaged Breeze theme and SDDM Wayland listener ready"
}

case "${4:-setup}" in
    greeter) check_greeter; exit ;;
    fresh)
        before=$(loginctl show-seat seat0 -p ActiveSession --value)
        sudo systemctl restart sddm
        check_greeter
        after=$(loginctl show-seat seat0 -p ActiveSession --value)
        [[ -n $before && -n $after && $before != "$after" ]]
        echo "PASS: new greeter after calibration, no local keys in measured logins"
        exit ;;
    desktop) check_plasma; exit ;;
    logout) check_service; logout_plasma; exit ;;
    setup) ;;
    *) exit 2 ;;
esac

sudo apt-get update -qq
install_packages sddm kwin-wayland qt6-wayland qml6-module-qtquick qml6-module-qtqml-workerscript \
    dbus-x11 libgl1-mesa-dri libayatana-appindicator3-1 sddm-theme-breeze
install_packages --no-install-recommends plasma-session-wayland plasma-desktop xdg-desktop-portal-kde \
    xdg-desktop-portal libglib2.0-bin xwayland
dpkg-query -W sddm kwin-wayland sddm-theme-breeze plasma-workspace plasma-session-wayland
test -f /usr/share/wayland-sessions/plasma.desktop
test -f /usr/share/sddm/themes/breeze/Main.qml
sudo systemctl stop sddm
sudo useradd -m -s /bin/bash plasma
# The controller sets the per-run test password before connecting.
printf 'plasma:%s\n' "$(openssl rand -hex 20)" | sudo chpasswd
home=$(getent passwd sddm | cut -d: -f6)
sudo install -d -o sddm -g sddm "$home/.config" "$home/.config/rustdesk"
sudo install -d /etc/sddm.conf.d
sudo tee /etc/default/keyboard >/dev/null <<EOF
XKBMODEL="pc105"
XKBLAYOUT="$layout"
XKBVARIANT=""
XKBOPTIONS=""
EOF
sudo tee "$home/.config/kxkbrc" >/dev/null <<EOF
[Layout]
Use=true
LayoutList=$layout
Model=pc105
EOF
sudo tee /etc/sddm.conf.d/99-greeter.conf >/dev/null <<EOF
[General]
DisplayServer=wayland
GreeterEnvironment=QT_QUICK_BACKEND=software
[Wayland]
CompositorCommand=kwin_wayland --no-lockscreen --no-global-shortcuts
[Theme]
Current=breeze
[Users]
MinimumUid=$(id -u plasma)
MaximumUid=$(id -u plasma)
[Autologin]
User=
Session=
EOF
sudo systemctl restart sddm
wait_session sddm greeter
sudo modprobe uinput
umask 077
printf "password = '%s'\n" "$(cat "$share/password")" > RustDesk.toml
cat > RustDesk2.toml <<'EOF'
[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
approve-mode = 'password'
verification-method = 'use-permanent-password'
allow-drm-capture = 'Y'
EOF
sudo install -d -m 700 /root/.config/rustdesk
sudo install -m 600 RustDesk*.toml /root/.config/rustdesk/
sudo install -m 600 -o sddm -g sddm RustDesk*.toml "$home/.config/rustdesk/"
sudo install -d -m 700 -o plasma -g plasma /home/plasma/.config{,/rustdesk}
sudo install -m 600 -o plasma -g plasma RustDesk*.toml /home/plasma/.config/rustdesk/
install_packages "$share/rustdesk.deb"
sudo systemctl restart rustdesk
systemctl show rustdesk -p InvocationID --value > "$HOME/service-invocation"
