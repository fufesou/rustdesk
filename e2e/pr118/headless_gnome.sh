#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "$0")" && pwd)
bundle=$1
state=$2
export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=pr118-wayland GDK_BACKEND=wayland
export GTK_A11Y=atspi LIBGL_ALWAYS_SOFTWARE=1 GSETTINGS_BACKEND=memory LC_ALL=C.UTF-8
export RUSTDESK_FORCED_DISPLAY_SERVER=wayland

pipewire > "$state/pipewire.log" 2>&1 &
shell_args=(--headless --wayland --no-x11 --virtual-monitor 1280x800 --wayland-display "$WAYLAND_DISPLAY" --sm-disable)
gnome-shell "${shell_args[@]}" > "$state/gnome-shell.log" 2>&1 &
desktop=$!
for attempt in {1..40}; do
    if [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" && -S "$XDG_RUNTIME_DIR/pipewire-0" ]]; then break; fi
    kill -0 "$desktop"
    sleep 0.25
done
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
test -S "$XDG_RUNTIME_DIR/pipewire-0"
wireplumber > "$state/wireplumber.log" 2>&1 &
dbus-update-activation-environment XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_SESSION_TYPE WAYLAND_DISPLAY GDK_BACKEND GTK_A11Y
gdbus wait --session --timeout 15 org.gnome.Mutter.RemoteDesktop
gdbus wait --session --timeout 15 org.gnome.Mutter.ScreenCast
gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop \
    --method org.freedesktop.DBus.Properties.Get org.freedesktop.portal.RemoteDesktop version
gdbus introspect --session --dest org.freedesktop.impl.portal.desktop.gnome \
    --object-path /org/freedesktop/portal/desktop | grep -F 'interface org.freedesktop.impl.portal.RemoteDesktop'
/usr/bin/python3 "$scripts/portal_probe.py" observe "$state/portal-axis.jsonl" &
/usr/bin/python3 "$scripts/portal_probe.py" approve "$state/portal-approved" &
exec /usr/bin/python3 "$scripts/portable.py" "$bundle" "$state/password" "$state/position"
