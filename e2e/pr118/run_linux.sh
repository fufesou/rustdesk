#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "$0")" && pwd)
test_dir=$(mktemp -d /tmp/pr118.XXXXXX)
chmod 755 "$test_dir"
controller_packages=("$RUNNER_TEMP"/pr118-controller-deb/*.deb)
host_packages=("$RUNNER_TEMP"/pr118-host-deb/*.deb)
[[ ${#controller_packages[@]} == 1 && -f "${controller_packages[0]}" ]]
[[ ${#host_packages[@]} == 1 && -f "${host_packages[0]}" ]]

prepare_controller() {
    controller_bundle="$test_dir/controller-package"
    dpkg-deb -x "${controller_packages[0]}" "$controller_bundle"
    export PR118_HOME="$test_dir/controller"
    mkdir -m 700 "$PR118_HOME" "$PR118_HOME/runtime"
    export PR118_LIBRARY="$controller_bundle/usr/share/rustdesk/lib/librustdesk.so"
    export PR118_ADDRESS=127.0.0.1:21118
}

install_runtime() {
    sudo apt-get update -qq
    sudo apt-get -y -qq satisfy "$(dpkg-deb -f "${controller_packages[0]}" Depends)"
    sudo apt-get install -y -qq dbus-x11 gir1.2-gtk-3.0 python3-gi xauth xvfb \
        libayatana-appindicator3-1 libegl1 libgl1-mesa-dri
}

start_portable() {
    host_home="$test_dir/host"
    bundle="$test_dir/host-package"
    dpkg-deb -x "${host_packages[0]}" "$bundle"
    sudo useradd --system --no-create-home --home-dir "$host_home" pr118host
    sudo install -d -m 755 -o pr118host "$host_home"
    sudo install -d -m 700 -o pr118host "$host_home/runtime"
    install -m 644 "$scripts/portable.py" "$test_dir/portable.py"
    local -a command=(xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' \
        /usr/bin/python3 "$test_dir/portable.py" "$bundle" "$host_home/password" "$host_home/position")
    case "$PR118_BACKEND" in
        gnome-portal)
            sudo apt-get install -y -qq gnome-shell xdg-desktop-portal-gnome pipewire wireplumber at-spi2-core gir1.2-atspi-2.0 socat
            install -m 644 "$scripts/headless_gnome.sh" "$scripts/portal_probe.py" "$test_dir/"
            export PR118_PORTAL_DIR="$host_home"
            command=(bash "$test_dir/headless_gnome.sh" "$bundle" "$host_home")
            ;;
        kde-portal)
            sudo apt-get install -y -qq kwin-wayland xdg-desktop-portal-kde qtwayland5 pipewire wireplumber
            install -m 755 /usr/bin/kwin_wayland "$test_dir/kwin_wayland"
            install -m 644 "$scripts/headless_kde.sh" "$scripts/portal_probe.py" "$test_dir/"
            export PR118_PORTAL_DIR="$host_home"
            command=(bash "$test_dir/headless_kde.sh" "$bundle" "$host_home")
            ;;
    esac
    export PR118_PASSWORD_FILE="$PR118_HOME/password" PR118_TARGET="$host_home/position"
    (umask 077; python3 -c 'import secrets; print(secrets.token_hex(16))' > "$PR118_PASSWORD_FILE")
    sudo install -m 600 -o pr118host "$PR118_PASSWORD_FILE" "$host_home/password"
    sudo -u pr118host env -i PATH=/usr/bin:/bin HOME="$host_home" \
        XDG_CONFIG_HOME="$host_home/config" XDG_RUNTIME_DIR="$host_home/runtime" \
        XDG_SESSION_TYPE=x11 LD_LIBRARY_PATH="$bundle/usr/share/rustdesk/lib" \
        dbus-run-session -- "${command[@]}" \
        > "$test_dir/host.log" 2>&1 &
    host_pid=$!
    for attempt in {1..35}; do
        if [[ -s "$PR118_TARGET" ]]; then return; fi
        kill -0 "$host_pid"
        sleep 1
    done
    echo "The portable RustDesk host did not expose the $PR118_BACKEND target" >&2
    return 1
}

start_installed() {
    sudo apt-get install -y -qq acl cloud-image-utils qemu-system-x86 qemu-utils
    test -c /dev/kvm
    sudo setfacl -m "u:$(id -u):rw" /dev/kvm
    export PR118_GUEST_DIR="$test_dir/guest/share"
    bash "$scripts/boot_guest.sh" "$test_dir/guest" "${host_packages[0]}" "$PR118_MODE" \
        > "$test_dir/guest.log" 2>&1
    export PR118_PASSWORD_FILE="$PR118_GUEST_DIR/password" PR118_TARGET="$PR118_GUEST_DIR/position"
}

run_controller() {
    local test_file=pr118_controller_test.dart
    if [[ "$PR118_CHECKS" == scrollbar ]]; then test_file=pr118_scrollbar_test.dart; fi
    if [[ "$PR118_CHECKS" == viewers ]]; then test_file=pr118_viewers_test.dart; fi
    cd "$GITHUB_WORKSPACE/app/flutter"
    PUB_CACHE="${PUB_CACHE:-$HOME/.pub-cache}" HOME="$PR118_HOME" \
        NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
        XDG_CONFIG_HOME="$PR118_HOME/config" XDG_RUNTIME_DIR="$PR118_HOME/runtime" \
        XDG_SESSION_TYPE=x11 LD_LIBRARY_PATH="$(dirname "$PR118_LIBRARY")" \
        dbus-run-session -- xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' \
        flutter --no-version-check test --no-pub --reporter expanded "test/$test_file" \
        > "$test_dir/controller-${PR118_PHASE:-input}.log" 2>&1
}

run_portal() {
    local proxy_port=21119
    socat "TCP-LISTEN:$proxy_port,bind=127.0.0.1,reuseaddr" TCP:127.0.0.1:21118 \
        > "$test_dir/transport.log" 2>&1 &
    export PR118_PORTAL_PROXY_PID=$!
    for attempt in {1..20}; do
        if ss -H -ltn "sport = :$proxy_port" | awk 'END {exit NR == 0}'; then break; fi
        kill -0 "$PR118_PORTAL_PROXY_PID"
        sleep 0.25
    done
    export PR118_ADDRESS="127.0.0.1:$proxy_port" PR118_PHASE=interrupted
    run_controller
    export PR118_ADDRESS=127.0.0.1:21118 PR118_PHASE=reconnected
    run_controller
}

publish_logs() {
    for log in "$test_dir/"*.log "$test_dir/guest/share/guest-"*.log "$test_dir/host/"*.log; do
        if [[ -f "$log" ]]; then
            sed -E 's/\b[[:digit:]]{6,}\b/<number>/g; s/\b[[:xdigit:]]{32,}\b/<redacted>/g' "$log" \
                | tee "$PR118_EVIDENCE/$(basename "$log")"
        fi
    done
    if [[ -n "${PR118_PORTAL_DIR:-}" && -f "$PR118_PORTAL_DIR/portal-axis.jsonl" ]]; then
        cp "$PR118_PORTAL_DIR/portal-axis.jsonl" "$PR118_EVIDENCE/"
    fi
}

finish() {
    if [[ -n "${PR118_PORTAL_PROXY_PID:-}" ]]; then
        kill "$PR118_PORTAL_PROXY_PID" 2>/dev/null || true
    fi
    if [[ -n "${consent_pid:-}" ]]; then
        kill "$consent_pid" 2>/dev/null || true
    fi
    if [[ -n "${host_home:-}" ]] && id pr118host >/dev/null 2>&1; then
        sudo pkill -u pr118host || true
    fi
    if [[ -f "$test_dir/guest/qemu.pid" ]]; then
        if [[ "$PR118_BACKEND" == installed-wayland ]]; then
            if ! timeout 20 bash "$scripts/boot_guest.sh" "$test_dir/guest" diagnostics \
                > "$test_dir/guest-service.log" 2>&1; then
                echo 'Could not collect the Wayland service diagnostics' >> "$test_dir/guest-service.log"
            fi
        fi
        kill "$(cat "$test_dir/guest/qemu.pid")" || true
    fi
    publish_logs
}

trap finish EXIT
install_runtime
prepare_controller
case "$PR118_BACKEND" in
    portable|gnome-portal|kde-portal) start_portable ;;
    installed|installed-wayland|cosmic-portal) start_installed ;;
    *) echo "Unknown Linux backend: $PR118_BACKEND" >&2; exit 1 ;;
esac
if [[ "$PR118_BACKEND" == gnome-portal && "$PR118_MODE" == smooth && "$PR118_CHECKS" == portal ]]; then
    run_portal
elif [[ "$PR118_BACKEND" == cosmic-portal ]]; then
    export PR118_PORTAL_DIR="$PR118_GUEST_DIR"
    python3 "$scripts/portal_probe.py" approve-cosmic "$test_dir/guest" \
        > "$test_dir/consent.log" 2>&1 &
    consent_pid=$!
    run_controller
    wait "$consent_pid"
else
    run_controller
fi
if [[ "$PR118_CHECKS" == regressions || "$PR118_CHECKS" == kernel ]]; then
    cp "$PR118_GUEST_DIR/wheel.json" "$PR118_EVIDENCE/"
    python3 "$scripts/wheel_probe.py" verify "$PR118_GUEST_DIR" | tee "$PR118_EVIDENCE/wheel-events.txt"
fi
