#!/usr/bin/env bash
set -euo pipefail
cd "$GITHUB_WORKSPACE/harness/e2e/pr17508"
adb root
adb wait-for-device
adb install --no-incremental -r -g "$GITHUB_WORKSPACE/packages/rustdesk.apk"
adb install --no-incremental -r "$RUNNER_TEMP/clipboard-probe.apk"
adb shell settings put global window_animation_scale 0
adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0
# Acknowledge the emulated device's first-use fullscreen education prompt.
adb shell settings put secure immersive_mode_confirmations confirmed
adb shell svc power stayon true
adb shell wm size 720x1280
adb shell wm density 240
adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
adb shell am start -W -a android.intent.action.MAIN -c android.intent.category.HOME
# This isolated virtual phone grants the normal MediaProjection request and the overlay used by the host.
adb shell appops set com.carriez.flutter_hbb PROJECT_MEDIA allow
adb shell appops set com.carriez.flutter_hbb SYSTEM_ALERT_WINDOW allow
export XDG_CONFIG_HOME="$RUNNER_TEMP/rd-config" XDG_RUNTIME_DIR="$RUNNER_TEMP/rd-runtime"
mkdir -m 700 -p "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR"
export XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 RUSTDESK_FORCED_DISPLAY_SERVER=x11
export NO_AT_BRIDGE=1 LIBGL_ALWAYS_SOFTWARE=1
dbus-run-session -- xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' \
  bash -c 'openbox >"$RUNNER_TEMP/openbox.log" 2>&1 & exec /usr/bin/python3 -u cases.py'
