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
    prepare_android_guest
    start_observer
    adb shell am start -W -n com.carriez.flutter_hbb/.MainActivity
    wait "$observer"
    python3 "$scripts/wheel_probe.py" verify-mobile "$state/guest/share" \
        | tee "$PR118_EVIDENCE/android-linux-wheel.txt"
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
    for log in "$state/guest.log" "$state/guest/share/guest-wheel.log"; do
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
    xcrun simctl launch "$device" com.carriez.flutterHbb
    wait "$observer"
}

case "$1" in
    prepare) prepare_peer ;;
    android) android ;;
    ios) ios ;;
    *) echo "Unknown mobile probe command: $1" >&2; exit 1 ;;
esac
