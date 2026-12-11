#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "$0")" && pwd)
state="$RUNNER_TEMP/pr118-mobile"
python="$state/venv/bin/python"
export PYTHONPATH="$state"

prepare_peer() {
    mkdir -m 700 -p "$state"
    python3 -m venv "$state/venv"
    "$python" -m pip install --quiet --disable-pip-version-check 'grpcio-tools==1.76.0'
    proto="$GITHUB_WORKSPACE/app/libs/base/protos"
    "$python" -m grpc_tools.protoc -I "$proto" --python_out="$state" "$proto/message.proto"
    "$python" "$scripts/mobile_peer.py" configure "$state/config.json" "$PR118_PLATFORM"
    cp "$scripts/mobile_probe.dart" "$GITHUB_WORKSPACE/app/flutter/lib/pr118_mobile.dart"
}

start_observer() {
    "$python" -u "$scripts/mobile_peer.py" serve "$state/config.json" "$state/ready" \
        > "$PR118_EVIDENCE/native-scroll.log" 2>&1 &
    observer=$!
    for attempt in {1..20}; do
        if [[ -f "$state/ready" ]]; then return; fi
        kill -0 "$observer"
        sleep 0.25
    done
    echo 'The mobile packet observer did not start' >&2
    return 1
}

android() {
    adb install "$state/rustdesk.apk"
    adb shell getprop ro.build.version.sdk > "$PR118_EVIDENCE/android-api.txt"
    test "$(cat "$PR118_EVIDENCE/android-api.txt")" = "$PR118_API"
    case "$PR118_MOBILE_BACKEND" in
        installed) prepare_android_guest ;;
        gnome-portal) prepare_android_portal ;;
        *) echo "Unsupported Android target: $PR118_MOBILE_BACKEND" >&2; return 1 ;;
    esac
    start_observer
    adb shell am start -W -n com.carriez.flutter_hbb/.MainActivity
    wait "$observer"
    if [[ "$PR118_MOBILE_BACKEND" == gnome-portal ]]; then
        verify_android_portal | tee "$PR118_EVIDENCE/android-portal-events.txt"
    else
        python3 "$scripts/wheel_probe.py" verify-mobile "$state/guest/share" \
            | tee "$PR118_EVIDENCE/android-linux-wheel.txt"
    fi
}

prepare_android_portal() {
    local packages=("$RUNNER_TEMP"/pr118-mobile-host/*.deb)
    [[ ${#packages[@]} == 1 && -f "${packages[0]}" ]]
    portal_dir=$(mktemp -d /tmp/pr118-android-portal.XXXXXX)
    chmod 755 "$portal_dir"
    dpkg-deb -x "${packages[0]}" "$portal_dir/package"
    sudo apt-get -y -qq satisfy "$(dpkg-deb -f "${packages[0]}" Depends)"
    sudo apt-get install -y -qq dbus-x11 gir1.2-gtk-3.0 python3-gi libayatana-appindicator3-1 \
        libegl1 libgl1-mesa-dri gnome-shell xdg-desktop-portal-gnome pipewire wireplumber at-spi2-core gir1.2-atspi-2.0
    local host="$portal_dir/host"
    sudo useradd --system --no-create-home --home-dir "$host" pr118host
    trap finish_android_guest EXIT
    sudo install -d -m 755 -o pr118host "$host"
    sudo install -d -m 700 -o pr118host "$host/runtime"
    install -m 644 "$scripts/headless_gnome.sh" "$scripts/portable.py" "$scripts/portal_probe.py" "$portal_dir/"
    jq -ej .PR118_PASSWORD "$state/config.json" | sudo -u pr118host bash -c 'umask 077; cat > "$1"' _ "$host/password"
    local lib="$portal_dir/package/usr/share/rustdesk/lib"
    sudo -u pr118host env -i PATH=/usr/bin:/bin HOME="$host" \
        XDG_CONFIG_HOME="$host/config" XDG_RUNTIME_DIR="$host/runtime" LD_LIBRARY_PATH="$lib" \
        dbus-run-session -- bash "$portal_dir/headless_gnome.sh" "$portal_dir/package" "$host" \
        > "$portal_dir/host.log" 2>&1 &
    local portal_pid=$!
    for attempt in {1..35}; do
        if [[ -s "$host/position" ]]; then return; fi
        kill -0 "$portal_pid"
        sleep 1
    done
    echo 'The Android native GNOME target did not start' >&2
    return 1
}

verify_android_portal() {
    python3 - "$portal_dir/host/portal-axis.jsonl" <<'PY'
import json
from pathlib import Path
import sys
import time

log = Path(sys.argv[1])
finish = {"x": 0, "y": 0, "finish": True}
expected = [{"x": -2, "y": 3, "finish": False}, finish,
            {"x": 2, "y": -3, "finish": False}, finish]
deadline = time.monotonic() + 50
while time.monotonic() < deadline:
    events = [json.loads(line) for line in log.read_text().splitlines()]
    if len(events) >= len(expected):
        if events != expected:
            raise AssertionError(f"Unexpected Android portal events: {events}")
        print(f"Native GNOME portal received {events}")
        break
    time.sleep(0.1)
else:
    raise TimeoutError(f"Missing Android portal events: {events}")
PY
}

prepare_android_guest() {
    local packages=("$RUNNER_TEMP"/pr118-mobile-host/*.deb)
    [[ ${#packages[@]} == 1 && -f "${packages[0]}" ]]
    (umask 077; jq -ej .PR118_PASSWORD "$state/config.json" > "$state/guest-password")
    trap finish_android_guest EXIT
    PR118_BACKEND=installed PR118_GUEST_FORWARD_PORT=21119 PR118_GUEST_PASSWORD_FILE="$state/guest-password" \
        bash "$scripts/boot_guest.sh" "$state/guest" "${packages[0]}" high-resolution \
        > "$state/guest.log" 2>&1
}

finish_android_guest() {
    adb logcat -d -s flutter \
        | sed -n '/PR118 \(wire\|Linux wheel\) /s/.*PR118 /PR118 /p' \
        > "$PR118_EVIDENCE/android-probe.log"
    if [[ -f "$state/guest/share/wheel.json" ]]; then
        cp "$state/guest/share/wheel.json" "$PR118_EVIDENCE/android-wheel.json"
    fi
    if [[ -f "$state/guest/qemu.pid" ]]; then
        kill "$(cat "$state/guest/qemu.pid")"
    fi
    if [[ -n "${portal_dir:-}" ]]; then
        sudo pkill -u pr118host || true
    fi
    for log in "$state/guest.log" "$state/guest/share/guest-wheel.log" "${portal_dir:-/dev/null}/host.log"; do
        if [[ -f "$log" ]]; then
            sed -E 's/\b[[:digit:]]{6,}\b/<number>/g; s/\b[[:xdigit:]]{32,}\b/<redacted>/g' "$log" \
                > "$PR118_EVIDENCE/android-$(basename "$log")"
        fi
    done
}

ios() {
    read -r runtime device < <(xcrun simctl list -j devices available | jq -r '
        [.devices | to_entries[] | .key as $runtime | .value[]
         | select(.state == "Shutdown" and (.name | startswith("iPhone")))
         | [$runtime, .udid]][0] // empty | @tsv')
    test -n "$device"
    printf '%s\n' "$runtime" > "$PR118_EVIDENCE/ios-runtime.txt"
    xcrun simctl boot "$device"
    trap 'xcrun simctl shutdown "$device"' EXIT
    xcrun simctl bootstatus "$device" -b
    xcrun simctl install "$device" "$GITHUB_WORKSPACE/app/flutter/build/ios/iphonesimulator/Runner.app"
    start_observer
    xcrun simctl launch --console "$device" com.carriez.flutterHbb > "$state/ios-console.log" 2>&1 &
    local result=0
    wait "$observer" || result=$?
    sed -E -n '/PR118 |[Ee]rror:|ERROR:|[Ee]xception|[Ff]ailed |Could not |dyld|initializing FFI/{
        s/[[:xdigit:]]{16,}/<redacted>/g
        s/[[:digit:]]{6,}/<number>/g
        p
    }' "$state/ios-console.log" > "$PR118_EVIDENCE/ios-console.log"
    return "$result"
}

case "$1" in
    prepare) prepare_peer ;;
    android) android ;;
    ios) ios ;;
    *) echo "Unknown mobile probe command: $1" >&2; exit 1 ;;
esac
