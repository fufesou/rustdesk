#!/usr/bin/env bash
set -euo pipefail
share=/mnt/pr118
scenario=${3:?}
layout=${scenario%%-*}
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

session_endpoints() {
    sudo grep -zoE '^(WAYLAND_DISPLAY|DBUS_SESSION_BUS_ADDRESS)=.+' "/proc/$1/environ" | tr '\0' '\n' | sort
}

check_endpoints() {
    local pid=$1 phase=$2 portal endpoints
    if sudo grep -zqE '^(WAYLAND_DISPLAY|DBUS_SESSION_BUS_ADDRESS)=.' "/proc/$pid/environ"; then
        # A later service refresh may discover SDDM's own portal after the seat transition.
        if [[ $phase != replacement ]]; then
            echo "The initial greeter listener inherited a display or session bus" >&2
            return 1
        fi
        endpoints=$(session_endpoints "$pid")
        for portal in $(pgrep -u sddm -f '(^|/)xdg-desktop-portal'); do
            if [[ $endpoints == "$(session_endpoints "$portal")" ]]; then
                echo "PASS: replacement listener endpoints match SDDM's portal"
                return
            fi
        done
        echo "Replacement listener endpoints do not match an SDDM portal" >&2
        return 1
    else
        [[ $? == 1 ]]
        echo "PASS: $phase greeter listener has no named display or session bus"
    fi
}

cycle() {
    local pid
    check_service
    # SDDM auto-login runs once per display manager start. Leave RustDesk running.
    sudo systemctl restart sddm
    wait_session plasma user
    pid=$(wait_listener plasma)
    for attempt in {1..60}; do
        if pgrep -u plasma -x plasmashell >/dev/null &&
           plasma_session systemctl --user is-active --quiet plasma-workspace.target &&
           sudo grep -zq '^WAYLAND_DISPLAY=.' "/proc/$pid/environ" &&
           sudo grep -zq '^DBUS_SESSION_BUS_ADDRESS=.' "/proc/$pid/environ"; then
            break
        fi
        sleep 1
        pid=$(wait_listener plasma)
    done
    pgrep -u plasma -x plasmashell >/dev/null
    plasma_session systemctl --user is-active plasma-workspace.target
    # Let the Plasma startup jobs finish before asking KDE to end the session.
    sleep 5
    pid=$(wait_listener plasma)
    sudo grep -zq '^WAYLAND_DISPLAY=.' "/proc/$pid/environ"
    sudo grep -zq '^DBUS_SESSION_BUS_ADDRESS=.' "/proc/$pid/environ"
    umask 077
    sudo grep -zE '^(DISPLAY|XAUTHORITY)=.' "/proc/$pid/environ" | sort -z > "$HOME/desktop-x11" || test "$?" -eq 1
    echo "PASS: Plasma Wayland server has a display and session bus"
    if [[ $scenario == de-direct ]]; then
        # Force consecutive seat observations without an empty seat in between.
        sudo systemctl kill --kill-whom=main --signal=STOP rustdesk
        trap 'sudo systemctl kill --kill-whom=main --signal=CONT rustdesk' EXIT
        echo "Paused service main process until the greeter owns seat0"
    fi
    logout_plasma
    if [[ $scenario == de-direct ]]; then
        sudo systemctl kill --kill-whom=main --signal=CONT rustdesk
        trap - EXIT
    fi
    pid=$(wait_listener sddm)
    check_endpoints "$pid" initial
    # The service can replace the early greeter server when seat input becomes ready.
    # Observe the next service refresh including its Wayland environment scan.
    sleep 5
    local settled
    settled=$(wait_listener sddm)
    if [[ $pid != "$settled" ]]; then
        echo "The greeter listener changed before reconnect"
        check_endpoints "$settled" replacement
    else
        echo "The greeter listener survived the service refresh"
    fi
    pid=$settled
    echo "$pid" > "$HOME/checked-listener"
    check_service
    echo "PASS: SDDM owns the new RustDesk listener"
}

if [[ ${4:-} == check-listener ]]; then
    pid=$(cat "$HOME/checked-listener")
    current=$(wait_listener sddm)
    if [[ $pid != "$current" ]]; then
        echo "The greeter listener changed during input" >&2
        exit 1
    fi
    for var in WAYLAND_DISPLAY WAYLAND_SOCKET DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS RUSTDESK_DRM_CAPTURE; do
        if sudo grep -zq "^$var=." "/proc/$current/environ"; then echo "SDDM environment: $var present"; else echo "SDDM environment: $var absent"; fi
    done
    if sudo grep -zq '^DISPLAY=.' "/proc/$current/environ"; then
        if [[ -s "$HOME/desktop-x11" ]] && sudo grep -zE '^(DISPLAY|XAUTHORITY)=.' "/proc/$current/environ" | sort -z | cmp -s - "$HOME/desktop-x11"; then
            echo "SDDM X11: both variable values match the previous desktop"
        fi
        sudo python3 - "$current" <<'PY'
import os, pathlib, subprocess, sys
fields = pathlib.Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0")
named = [os.fsdecode(v) for v in fields if v.startswith((b"DISPLAY=", b"XAUTHORITY="))]
probe = """
import ctypes
x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p
print("SDDM X11: XOpenDisplay", "connected" if x.XOpenDisplay(None) else "unavailable")
"""
subprocess.run(["sudo", "-u", "sddm", "env", "-i", *named, "/usr/bin/python3", "-c", probe],
               check=True, timeout=5)
PY
    fi
    sudo journalctl -b --since "-10 seconds" -o cat --no-pager |
        awk 'match($0, /Public field (mismatch|match) [0-9]+ (case|other|complete|ascii|late)/) {print substr($0,RSTART,RLENGTH)}'
    check_service
    echo "PASS: SDDM listener stayed active throughout the input test"
    exit 0
fi
if [[ ${4:-} == caps ]]; then
    expected=${5:?}
    [[ $expected == on || $expected == off ]]
    # evtest --query checks the same kernel LED bit as get_led_state().
    for name in "AT Translated Set 2 keyboard" "RustDesk UInput Keyboard"; do
        devices=()
        for event in /sys/class/input/event*; do
            if [[ $(cat "$event/device/name") == "$name" ]]; then
                devices+=("/dev/input/${event##*/}")
            fi
        done
        if (( ${#devices[@]} != 1 )); then
            echo "Expected one $name, found ${#devices[@]}" >&2
            exit 1
        fi
        for attempt in {1..30}; do
            status=0
            sudo evtest --query "${devices[0]}" EV_LED LED_CAPSL || status=$?
            case $status in
                0) observed=off ;;
                10) observed=on ;;
                *) echo "LED query failed for $name" >&2; exit "$status" ;;
            esac
            if [[ $observed == "$expected" ]]; then break; fi
            sleep 0.1
        done
        echo "$name Caps Lock observed=$observed expected=$expected"
        [[ $observed == "$expected" ]]
    done
    exit 0
fi
if [[ ${4:-} == devices ]]; then
    sudo -u sddm python3 - <<'PY'
import json, os, pathlib, subprocess
runtime = pathlib.Path(f"/run/user/{os.geteuid()}")
ipc, = runtime.glob("sway-ipc.*.sock")
devices = json.loads(subprocess.check_output(["swaymsg", "-s", ipc, "-r", "-t", "get_inputs"]))
for device, language in [("AT Translated Set 2 keyboard", "German"), ("RustDesk UInput Keyboard", "English (US)")]:
    layouts = [d.get("xkb_active_layout_name") for d in devices if d["name"] == device and d["type"] == "keyboard"]
    if layouts != [language]:
        raise AssertionError(f"{device} expected {language}, found {layouts}")
    print(f"PASS: Sway uses {language} for {device}")
PY
    exit 0
fi
if [[ ${4:-} == cycle ]]; then
    cycle
    exit 0
fi
sudo apt-get update -qq
install_packages sddm kwin-wayland qt6-wayland qml6-module-qtquick qml6-module-qtqml-workerscript \
    dbus-x11 libgl1-mesa-dri libayatana-appindicator3-1 evtest
dpkg-query -W sddm kwin-wayland
compositor="kwin_wayland --no-lockscreen --no-global-shortcuts"
if [[ $scenario == us-sway ]]; then
    install_packages --no-install-recommends sway
    dpkg-query -W sway
    sudo tee /etc/sway/greeter.conf >/dev/null <<'EOF'
xwayland disable
default_border none
seat seat0 keyboard_grouping none
input type:keyboard xkb_layout us
input "1:1:AT_Translated_Set_2_keyboard" xkb_layout de
EOF
    compositor="/usr/bin/env WLR_RENDERER=pixman /usr/bin/sway --unsupported-gpu -c /etc/sway/greeter.conf"
fi
if [[ $scenario == de-logout || $scenario == de-direct ]]; then
    install_packages --no-install-recommends plasma-session-wayland plasma-desktop xdg-desktop-portal-kde \
        xdg-desktop-portal libglib2.0-bin xwayland
    dpkg-query -W plasma-workspace plasma-session-wayland
    test -f /usr/share/wayland-sessions/plasma.desktop
    sudo useradd -m -s /bin/bash plasma
    printf 'plasma:%s\n' "$(openssl rand -hex 20)" | sudo chpasswd
fi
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
CompositorCommand=$compositor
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
    readonly property string sample: "ßäöü-/yz@"
    color: !field.activeFocus ? "yellow" : field.text === "" ? "#00ff00" :
           field.text === sample.slice(0, 1) ? "#0000ff" : field.text === sample ? "#ff00ff" :
           sample.indexOf(field.text) === 0 ? "#00ffff" : "#ff0000"
    TextInput {
        id: field
        onTextChanged: {
            const expected = parent.sample.slice(0, text.length);
            if (text !== expected) {
                const reason = text.toLowerCase() === expected.toLowerCase() ? "case" :
                    "-/yz@".indexOf(text) === 0 ? "ascii" : parent.sample.indexOf(text) > 0 ? "late" : "other";
                console.log("Public field mismatch", text.length, reason);
            }
            else if (text === parent.sample)
                console.log("Public field match", text.length, "complete");
        }
        focus: true
        anchors.fill: parent
        activeFocusOnPress: true
        echoMode: TextInput.NoEcho
        Component.onCompleted: forceActiveFocus()
    }
}
EOF
sudo systemctl restart sddm
wait_session sddm greeter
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
if [[ $scenario == de-logout || $scenario == de-direct ]]; then
    sudo install -d -m 700 -o plasma -g plasma /home/plasma/.config{,/rustdesk}
    sudo install -m 600 -o plasma -g plasma RustDesk*.toml /home/plasma/.config/rustdesk/
fi
install_packages "$share/rustdesk.deb"
if [[ $scenario == de-xenv ]]; then
    sudo mkdir -p /run/systemd/system/rustdesk.service.d
    sudo tee /run/systemd/system/rustdesk.service.d/50-x11.conf >/dev/null <<'XENV'
[Service]
Environment=DISPLAY=:82 XAUTHORITY=/run/rd-absent-xauth
XENV
    sudo systemctl daemon-reload
    test ! -e /tmp/.X11-unix/X82
    echo "SDDM X11: configured absent X11 display on the parent service"
fi
sudo systemctl restart rustdesk
systemctl show rustdesk -p InvocationID --value > "$HOME/service-invocation"
wait_listener sddm > "$HOME/checked-listener"
echo "PASS: the SDDM account owns the RustDesk listener"
if [[ $scenario == de-logout || $scenario == de-direct ]]; then
    sudo tee -a /etc/sddm.conf.d/99-greeter.conf >/dev/null <<EOF
[Autologin]
User=plasma
Session=plasma.desktop
Relogin=false
EOF
fi
