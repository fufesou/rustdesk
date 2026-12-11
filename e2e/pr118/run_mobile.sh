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
    start_observer
    adb shell am start -W -n com.carriez.flutter_hbb/.MainActivity
    wait "$observer"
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
