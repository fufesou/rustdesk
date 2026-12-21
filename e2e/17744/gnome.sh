#!/usr/bin/env bash
set -euo pipefail
share=/mnt/pr118

install_packages() {
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >"$HOME/packages.log"
}

configure_gnome() {
    sudo install -d /etc/dconf/profile /etc/dconf/db/local.d /etc/dconf/db/gdm.d
    printf '%s\n' user-db:user system-db:local | sudo tee /etc/dconf/profile/user >/dev/null
    printf '%s\n' user-db:user system-db:local system-db:gdm file-db:/usr/share/gdm/greeter-dconf-defaults |
        sudo tee /etc/dconf/profile/gdm >/dev/null
    printf '%s\n' '[org/gnome/login-screen]' 'disable-user-list=true' |
        sudo tee /etc/dconf/db/gdm.d/01-legacy-input >/dev/null
    sudo tee /etc/dconf/db/local.d/01-legacy-input >/dev/null <<'EOF'
[org/gnome/login-screen]
disable-user-list=true
[org/gnome/desktop/input-sources]
sources=[('xkb', 'de')]
mru-sources=[('xkb', 'de')]
[org/gnome/desktop/interface]
enable-animations=false
[org/gnome/desktop/session]
idle-delay=uint32 0
[org/gnome/shell]
welcome-dialog-last-shown-version='100.0'
EOF
    sudo dconf update
    sudo tee /etc/default/keyboard >/dev/null <<'EOF'
XKBMODEL="pc105"
XKBLAYOUT="de"
XKBVARIANT=""
XKBOPTIONS=""
EOF
    sudo tee /etc/gdm3/custom.conf >/dev/null <<'EOF'
[daemon]
WaylandEnable=true
DefaultSession=gnome.desktop
EOF
}

# The only remote observation of the text is the color of the GTK window.
install_target() {
    sudo tee /usr/local/bin/gnome-input-test.py >/dev/null <<'PY'
import gi
import os
from pathlib import Path
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk

state = Path(os.environ["XDG_RUNTIME_DIR"]) / "legacy-entry-state"
window = Gtk.Window()
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
entry = Gtk.Entry()
area = Gtk.DrawingArea()

def draw(widget, context):
    text = entry.get_text()
    if text:
        color = (1, 0, 1) if text == 'ÄÖÜäöüß-/yz@' else (0, 0, 1)
    else:
        color = (0, 1, 0) if entry.has_focus() else (1, 0, 0)
    state.write_text({(1, 0, 1): 'matched', (0, 0, 1): 'different', (0, 1, 0): 'focused', (1, 0, 0): 'unfocused'}[color])
    context.set_source_rgb(*color)
    context.paint()

area.connect('draw', draw)
entry.connect('changed', lambda *_: area.queue_draw())
entry.connect('notify::has-focus', lambda *_: area.queue_draw())
box.pack_start(entry, False, True, 0)
box.pack_start(area, True, True, 0)
window.add(box)
window.fullscreen()
window.show_all()
window.present()
entry.grab_focus()
Gtk.main()
PY
}

active_user() {
    local sid
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    [[ -n $sid ]] || return 1
    [[ $(loginctl show-session "$sid" -p Type --value) == wayland ]] || return 1
    [[ $(loginctl show-session "$sid" -p Class --value) == "$1" ]] || return 1
    loginctl show-session "$sid" -p Name --value
}

wait_session() {
    local user
    for attempt in {1..75}; do
        if user=$(active_user "$1") && pgrep -u "$user" -x gnome-shell >/dev/null; then
            case "$1/$user" in
                greeter/gdm|greeter/gdm-greeter|user/rdtester) echo "$user"; return ;;
            esac
        fi
        sleep 1
    done
    echo "Missing active GNOME Wayland $1 session" >&2
    return 1
}

session_command() {
    local user=$1 runtime
    shift
    runtime="/run/user/$(id -u "$user")"
    sudo -u "$user" env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" "$@"
}

check_environment() {
    local user=$1 sources owner
    owner=$(session_command "$user" gdbus call --session --dest org.freedesktop.DBus \
        --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.NameHasOwner org.gnome.Shell)
    echo "GNOME Shell on the default bus: $owner"
    sources=$(session_command "$user" gsettings get org.gnome.desktop.input-sources sources)
    echo "Configured GNOME input sources: $sources"
    [[ $sources == *"('xkb', 'de')"* ]]
    if [[ $user != rdtester ]]; then
        session_command "$user" env DCONF_PROFILE=gdm gsettings get org.gnome.login-screen disable-user-list |
            grep -qx true
    fi
    echo "PASS: GNOME Shell on Wayland with German input ($user)"
}

wait_listener() {
    local pid
    for attempt in {1..75}; do
        pid=$(sudo ss -Hlpt '( sport = :21118 )' | sed -nE 's/.*"rustdesk",pid=([0-9]+).*/\1/p' | head -n1)
        if [[ -n $pid && $(ps -o uid= -p "$pid" | xargs) == "$(id -u "$1")" ]]; then
            echo "$pid"
            return
        fi
        sleep 1
    done
    echo "Missing RustDesk listener for $1" >&2
    return 1
}

check_service() {
    local current
    current=$(systemctl show rustdesk -p InvocationID --value)
    [[ -n $current && $current == "$(cat "$HOME/service-invocation")" ]]
    echo "PASS: RustDesk service invocation unchanged"
}

prepare_session() {
    local user
    user=$(wait_session "$1")
    if [[ $user == rdtester ]]; then
        for attempt in {1..60}; do
            if session_command "$user" systemctl --user is-active --quiet graphical-session.target; then
                break
            fi
            sleep 1
        done
        session_command "$user" systemctl --user is-active graphical-session.target
        if [[ -f "$HOME/with-xapp" ]]; then
            # Exercise the GNOME Wayland desktop with its Xwayland server already running.
            session_command "$user" systemd-run --user --quiet --collect --unit=gnome-clock /usr/bin/xclock
            sleep 2
            session_command "$user" systemctl --user is-active gnome-clock
            pgrep -u "$user" -x Xwayland >/dev/null
            echo "PASS: Xwayland active alongside the native Wayland desktop"
        fi
    fi
    local first
    first=$(wait_listener "$user")
    sleep 10
    wait_listener "$user" > "$HOME/listener"
    if pgrep -u "$user" -x Xwayland >/dev/null; then echo "Xwayland present before connection"; fi
    if [[ $first != "$(cat "$HOME/listener")" ]]; then
        echo "Listener changed while the session was starting"
    fi
    check_service
    check_environment "$user"
    echo "PASS: RustDesk listener owned by the active $1"
}

entry_state() {
    local state="/run/user/$(id -u rdtester)/legacy-entry-state"
    if sudo test -f "$state"; then
        sudo grep -xE 'matched|different|unfocused|focused' "$state" | sed 's/^/GTK entry: /'
    else
        echo "No GTK draw recorded"
    fi
}

start_target() {
    session_command rdtester systemd-run --user --quiet --collect --unit=gnome-input-test \
        --setenv=GDK_BACKEND=wayland /usr/bin/python3 /usr/local/bin/gnome-input-test.py
    sleep 3
    session_command rdtester systemctl --user is-active gnome-input-test
    entry_state
}

configure_rustdesk() {
    local account=$1 home
    home=$(getent passwd "$account" | cut -d: -f6)
    [[ -n $home && $home != / && $home != /nonexistent ]]
    sudo install -d -m 700 -o "$account" "$home/.config/rustdesk"
    sudo install -m 600 -o "$account" RustDesk*.toml "$home/.config/rustdesk/"
}

setup() {
    local greeter
    sudo apt-get update -qq
    install_packages gdm3 gnome-session gnome-shell xdg-desktop-portal-gnome pipewire wireplumber \
        gstreamer1.0-tools dbus-x11 dconf-cli python3-gi python3-gi-cairo gir1.2-gtk-3.0 libayatana-appindicator3-1
    dpkg-query -W gdm3 gnome-shell
    if [[ $(lsb_release -cs) == noble ]]; then
        install_packages x11-apps
        touch "$HOME/with-xapp"
    fi
    sudo systemctl stop gdm3
    sudo useradd -m -s /bin/bash rdtester
    sudo -u rdtester mkdir -p /home/rdtester/.config
    echo yes | sudo -u rdtester tee /home/rdtester/.config/gnome-initial-setup-done >/dev/null
    configure_gnome
    install_target
    sudo systemctl restart gdm3
    greeter=$(wait_session greeter)
    echo "PASS: initial GDM Wayland session ($greeter)"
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
    configure_rustdesk root
    configure_rustdesk "$greeter"
    configure_rustdesk rdtester
    install_packages "$share/rustdesk.deb"
    sudo systemctl restart rustdesk
    systemctl show rustdesk -p InvocationID --value > "$HOME/service-invocation"
}

diagnostics() {
    systemctl show gdm3 rustdesk -p ActiveState -p Result
    sudo journalctl -b -o cat --no-pager _COMM=gdm-session-wor |
        awk 'match($0, /authentication failure|session opened for user rdtester|session closed for user rdtester|user unknown|conversation failed|unable to open session/) {print "GDM PAM event:", substr($0,RSTART,RLENGTH)}'
    sudo journalctl -b -o cat --no-pager -u rustdesk |
        awk 'match($0, /Failed to create uinput|Rejected connection on protected uinput|uinput session changed|Failed to connect to uinput|failed to monitor|Got new connection of uinput ipc/) {print "GDM input service:", substr($0,RSTART,RLENGTH)}' |
        sort | uniq -c
    if [[ -s "$HOME/listener" ]]; then
        if sudo test -d "/proc/$(cat "$HOME/listener")"; then
            echo "Original listener still running"
        else
            echo "Original listener exited"
        fi
    fi
    entry_state
    sudo journalctl -b -o cat --no-pager _SYSTEMD_USER_UNIT=gnome-input-test.service |
        awk '/^(AttributeError|ImportError|ModuleNotFoundError|TypeError|ValueError|RuntimeError|KeyError):/ {print substr($0,1,120)}'
    sudo journalctl -b -o cat --no-pager |
        awk 'match($0, /authentication failure|session opened for user rdtester|session closed for user rdtester|GdmDisplay: Session never registered|Failed to create backend|Failed to start GNOME|Failed to start gdm|gnome-shell crashed|Unable to open display|No GPUs found|Failed to connect to bus|Failed to start session|Failed to raise RLIMIT/) {print substr($0,RSTART,RLENGTH)}' |
        sort | uniq -c
    sid=$(loginctl show-seat seat0 -p ActiveSession --value)
    if [[ -n $sid ]]; then
        loginctl show-session "$sid" -p Type -p Class -p Active
    fi
    sudo journalctl -b -u rustdesk --no-pager -o cat |
        awk 'match($0, /Uinput layout unavailable|Uinput layout refresh failed|Cannot determine the active XKB group|Uinput layout refresh exceeded|greeter --server did not stay up/) { print substr($0,RSTART,RLENGTH) }' |
        sort | uniq -c
    for account in gdm gdm-greeter rdtester; do
        if getent passwd "$account" >/dev/null; then
            home=$(getent passwd "$account" | cut -d: -f6)
            if sudo test -d "$home/.local/share/logs/RustDesk"; then
                echo "Layout diagnostics for $account"
                sudo find "$home/.local/share/logs/RustDesk" -type f -name '*.log' \
                    -exec awk 'match($0, /Uinput layout unavailable|Uinput layout refresh failed|Cannot determine the active XKB group|Uinput layout refresh exceeded|using legacy character mapping|Cannot connect to Xwayland|environment variable not found|Connection closed: (connection manager error|connection manager window closed|Reset by the peer|Peer close|End|Timeout)|start --server with user|[Ff]ailed to initialize|[Pp]anic|[Ff]ailed to connect to [a-zA-Z]+)/) {print substr($0,RSTART,RLENGTH)}' {} + |
                    sort | uniq -c
            fi
        fi
    done
}

case "$1" in
    legacy) setup ;;
    greeter|user) prepare_session "$1" ;;
    target) start_target ;;
    matched)
        sudo grep -qx matched "/run/user/$(id -u rdtester)/legacy-entry-state"
        test "$(wait_listener rdtester)" = "$(cat "$HOME/listener")" ;;
    logout)
        check_service
        if [[ ! -d /proc/$(cat "$HOME/listener") ]]; then echo "Listener exited after disconnect"; fi
        session_command rdtester gnome-session-quit --logout --no-prompt
        ;;
    diagnostics) diagnostics ;;
    *) exit 2 ;;
esac
