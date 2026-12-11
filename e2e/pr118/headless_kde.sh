#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "$0")" && pwd)
bundle=$1
state=$2
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=pr118-kde
export QT_QPA_PLATFORM=wayland GDK_BACKEND=wayland LIBGL_ALWAYS_SOFTWARE=1 LC_ALL=C.UTF-8
export RUSTDESK_FORCED_DISPLAY_SERVER=wayland

pipewire > "$state/pipewire.log" 2>&1 &
"$scripts/kwin_wayland" --virtual --socket "$WAYLAND_DISPLAY" --width 1280 --height 800 \
    --no-lockscreen --no-kactivities --no-global-shortcuts > "$state/kwin.log" 2>&1 &
desktop=$!
for attempt in {1..40}; do
    if [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" && -S "$XDG_RUNTIME_DIR/pipewire-0" ]]; then break; fi
    kill -0 "$desktop"
    sleep 0.25
done
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
test -S "$XDG_RUNTIME_DIR/pipewire-0"
wireplumber > "$state/wireplumber.log" 2>&1 &
dbus-update-activation-environment XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_SESSION_TYPE WAYLAND_DISPLAY QT_QPA_PLATFORM GDK_BACKEND
gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop \
    --method org.freedesktop.DBus.Properties.Get org.freedesktop.portal.RemoteDesktop version
gdbus introspect --session --dest org.freedesktop.impl.portal.desktop.kde \
    --object-path /org/freedesktop/portal/desktop | grep -F 'interface org.freedesktop.impl.portal.RemoteDesktop'
/usr/bin/python3 "$scripts/portal_probe.py" observe "$state/portal-axis.jsonl" &
exec /usr/bin/python3 "$scripts/portable.py" "$bundle" "$state/password" "$state/position"
