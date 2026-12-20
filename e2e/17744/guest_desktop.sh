#!/usr/bin/env bash
set -euo pipefail
share=/mnt/pr118
scenario=${3:?}
layout=${scenario%-stale}
[[ $layout == de || $layout == us ]]
install_packages() {
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >"$HOME/packages.log"
}
sudo apt-get update -qq
install_packages sddm kwin-wayland qt6-wayland qml6-module-qtquick qml6-module-qtqml-workerscript \
    dbus-x11 libgl1-mesa-dri libayatana-appindicator3-1
dpkg-query -W sddm kwin-wayland
sudo systemctl stop sddm
home=$(getent passwd sddm | cut -d: -f6)
sudo install -d -o sddm -g sddm "$home/.config" "$home/.config/rustdesk"
sudo install -d /etc/sddm.conf.d /usr/share/sddm/themes/legacy-input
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
Current=legacy-input
EOF
sudo tee /usr/share/sddm/themes/legacy-input/metadata.desktop >/dev/null <<'EOF'
[SddmGreeterTheme]
Name=Legacy input test
Type=sddm-theme
MainScript=Main.qml
QtVersion=6
EOF
# The test field has no login handler. Only the equality result reaches the controller.
sudo tee /usr/share/sddm/themes/legacy-input/Main.qml >/dev/null <<'EOF'
import QtQuick 2.15
Rectangle {
    width: 1024
    height: 768
    color: !field.activeFocus ? "yellow" : field.text === "" ? "#00ff00" :
           field.text === "-/yz" ? "#ff00ff" : field.text === "ß-zy" ? "#ff0000" : "#0000ff"
    TextInput {
        id: field
        focus: true
        anchors.fill: parent
        activeFocusOnPress: true
        echoMode: TextInput.NoEcho
        Component.onCompleted: forceActiveFocus()
    }
}
EOF
sudo systemctl restart sddm
for attempt in {1..45}; do
    sid=$(loginctl list-sessions --no-legend | awk '$3 == "sddm" && $4 == "seat0" {print $1; exit}')
    if [[ -n $sid && $(loginctl show-session "$sid" -p Type --value) == wayland ]]; then
        break
    fi
    sleep 1
done
test -n "$sid"
loginctl show-session "$sid" -p Class -p Type -p Active
test "$(loginctl show-session "$sid" -p Type --value)" = wayland
test "$(loginctl show-session "$sid" -p Class --value)" = greeter
test "$(loginctl show-session "$sid" -p Active --value)" = yes
if [[ $scenario == de-stale ]]; then
    sudo -u sddm python3 - <<'PY'
import os, socket
with socket.socket(socket.AF_UNIX) as stale:
    stale.bind(f"/run/user/{os.geteuid()}/wayland-31")
print("Created a stale socket next to KWin's live socket")
PY
fi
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
install_packages "$share/rustdesk.deb"
sudo systemctl restart rustdesk
for attempt in {1..60}; do
    pid=$(sudo ss -Hlpt '( sport = :21118 )' | sed -nE 's/.*"rustdesk",pid=([0-9]+).*/\1/p' | head -n1)
    if [[ -n "$pid" && $(ps -o euser= -p "$pid" | xargs) == sddm ]]; then
        echo "PASS: the SDDM account owns the RustDesk listener"
        exit 0
    fi
    sleep 1
done
echo 'Missing greeter listener' >&2
exit 1
