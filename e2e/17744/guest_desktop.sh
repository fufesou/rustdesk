#!/usr/bin/env bash
set -euo pipefail
umask 077
share="$HOME/fixture"
layout=${1:?}
[[ $layout == de || $layout == us ]]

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
        if [[ -n $pid && $(ps -o euser:24= -p "$pid" | xargs) == "$user" ]]; then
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
    wait_session plasmalogin greeter
}

check_plasma() {
    wait_session plasma user
    wait_listener plasma >/dev/null
    for attempt in {1..60}; do
        if pgrep -u plasma -x plasmashell >/dev/null &&
           plasma_session systemctl --user is-active --quiet plasma-workspace.target; then
            check_service
            echo "PASS: Plasma Login authenticated the disposable account and started Plasma Wayland"
            return
        fi
        sleep 1
    done
    echo "Missing active Plasma desktop after login" >&2
    return 1
}

greeter_session() {
    local runtime="/run/user/$(id -u plasmalogin)"
    sudo -u plasmalogin env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" "$@"
}

check_greeter() {
    wait_session plasmalogin greeter
    wait_listener plasmalogin >/dev/null
    sleep 5
    local pid list state
    pid=$(wait_listener plasmalogin)
    greeter_session systemctl --user show plasma-login.service plasma-login-kwin_wayland.service -p Id -p ActiveState -p SubState -p Result
    greeter_session systemctl --user is-active plasma-login.service
    list=$(greeter_session gdbus call --session --dest org.kde.keyboard --object-path /Layouts --method org.kde.KeyboardLayouts.getLayoutsList)
    echo "Plasma Login KWin layout: $list"
    [[ $list == "([('$layout',"* && $list != *"), ("* ]]
    [[ $(greeter_session qdbus-qt6 org.kde.keyboard /Layouts org.kde.KeyboardLayouts.getLayout) = 0 ]]
    state="$(getent passwd plasmalogin | cut -d: -f6)/.local/state/plasma-login-greeterstaterc"
    [[ $(greeter_session kreadconfig6 --file "$state" --group General --key LastLoggedInUser) = plasma ]]
    sudo awk 'BEGIN {RS="\0"; FS="="} /^(WAYLAND_DISPLAY|WAYLAND_SOCKET|DISPLAY|DBUS_SESSION_BUS_ADDRESS)=/ {print "Plasma Login listener:", $1, "present"}' "/proc/$pid/environ"
    if sudo grep -zq '^DISPLAY=.' "/proc/$pid/environ"; then
        sudo python3 - "$pid" <<'PY'
import os, pathlib, subprocess, sys
fields = pathlib.Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0")
named = [os.fsdecode(v) for v in fields if v.startswith((b"DISPLAY=", b"XAUTHORITY="))]
probe = """
import ctypes
x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p
print("Plasma Login X11: XOpenDisplay", "connected" if x.XOpenDisplay(None) else "unavailable")
"""
subprocess.run(["sudo", "-u", "plasmalogin", "env", "-i", *named, "/usr/bin/python3", "-c", probe],
               check=True, timeout=5)
PY
    fi
    check_service
    echo "PASS: Plasma Login Manager and the greeter listener are ready"
}

case "${2:?}" in
    greeter) check_greeter; exit ;;
    desktop) check_plasma; exit ;;
    logout) check_service; logout_plasma; exit ;;
    setup) ;;
    *) exit 2 ;;
esac

cat /etc/fedora-release
sudo dnf -q -y install \
    plasma-login-manager plasma-workspace plasma-desktop plasma-keyboard kwin kf6-kconfig \
    accountsservice plasma-breeze plasma-integration plasma-workspace-wallpapers kde-settings-plasma \
    kf6-kirigami kf6-kirigami-addons kf6-qqc2-desktop-style qt6-qt5compat qt6-qtdeclarative \
    mesa-libEGL mesa-libgbm mesa-vulkan-drivers libglvnd-glx \
    mesa-dri-drivers qt6-qttools qt6-qtwayland google-noto-sans-fonts pipewire wireplumber \
    xorg-x11-server-Xwayland xdg-desktop-portal-kde xkeyboard-config xz binutils iproute psmisc \
    libxdo alsa-lib gtk3 libXfixes libXtst libva gstreamer1-plugins-base libayatana-appindicator-gtk3 \
    pulseaudio-libs opus glib2 procps-ng openssl > "$HOME/packages.log"
rpm -q plasma-login-manager plasma-workspace kwin
test -f /usr/share/wayland-sessions/plasma.desktop
sudo modprobe uinput
sudo modprobe virtio_gpu
sudo localectl --no-convert set-x11-keymap "$layout" pc105
sudo useradd -m -c 'Cloud Tester' -s /bin/bash plasma
printf 'plasma:%s\n' "$(openssl rand -hex 20)" | sudo chpasswd
home=$(getent passwd plasmalogin | cut -d: -f6)
sudo install -d -m 750 -o plasmalogin -g plasmalogin "$home"
sudo install -d -m 700 -o plasmalogin -g plasmalogin "$home/.config" "$home/.config/rustdesk" "$home/.local" "$home/.local/state"
state="$home/.local/state/plasma-login-greeterstaterc"
sudo -u plasmalogin kwriteconfig6 --file "$state" --group General --key LastLoggedInUser plasma
sudo -u plasmalogin kwriteconfig6 --file "$state" --group General --key LastLoggedInSession plasma.desktop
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
sudo install -m 600 -o plasmalogin -g plasmalogin RustDesk*.toml "$home/.config/rustdesk/"
sudo install -d -m 700 -o plasma -g plasma /home/plasma/.config{,/rustdesk}
sudo install -m 600 -o plasma -g plasma RustDesk*.toml /home/plasma/.config/rustdesk/

# Run the exact same Flutter binary, plugin directory, DRM library and unit as the CI deb.
ar p "$share/rustdesk.deb" data.tar.xz | sudo tar -xJpf - -C / --no-same-owner ./usr/share/rustdesk ./usr/lib/rustdesk
sudo ln -s /usr/share/rustdesk/rustdesk /usr/bin/rustdesk
sudo install -m 644 /usr/share/rustdesk/files/systemd/rustdesk.service /etc/systemd/system/rustdesk.service
sudo restorecon -R /usr/share/rustdesk /usr/lib/rustdesk /usr/bin/rustdesk /etc/systemd/system/rustdesk.service "$home" /home/plasma
for f in /usr/share/rustdesk/{rustdesk,lib/librustdesk.so} /usr/lib/rustdesk/libdrmtap.so.0; do
    if LD_LIBRARY_PATH=/usr/share/rustdesk/lib ldd "$f" | grep 'not found'; then exit 1; fi
done
sudo systemctl daemon-reload
sudo systemctl enable plasmalogin
sudo systemctl start graphical.target
wait_session plasmalogin greeter
sudo systemctl start rustdesk
systemctl show rustdesk -p InvocationID --value > "$HOME/service-invocation"
