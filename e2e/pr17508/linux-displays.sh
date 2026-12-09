#!/usr/bin/env bash
set -euo pipefail
script=$(realpath "$0")
suite=$(dirname "$script")

if [[ ${1:-} == wayland ]]; then
  mkdir -m 700 -p "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME/xdg-desktop-portal" "$XDG_CONFIG_HOME/xdg-desktop-portal-wlr"
  printf '[preferred]\norg.freedesktop.impl.portal.ScreenCast=wlr\n' > "$XDG_CONFIG_HOME/xdg-desktop-portal/sway-portals.conf"
  printf '[screencast]\nchooser_type=none\n' > "$XDG_CONFIG_HOME/xdg-desktop-portal-wlr/config"
  printf 'xwayland disable\noutput * resolution 1280x800\n' > "$XDG_CONFIG_HOME/sway.conf"
  WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 sway -c "$XDG_CONFIG_HOME/sway.conf" &
  compositor=$!
  trap 'kill "$compositor"' EXIT
  for ((attempt=0; attempt<100; attempt++)); do
    kill -0 "$compositor"
    if [[ -S "$XDG_RUNTIME_DIR/wayland-1" ]] && compgen -G "$XDG_RUNTIME_DIR/sway-ipc.*.sock" > /dev/null; then
      break
    fi
    sleep .1
  done
  export WAYLAND_DISPLAY=wayland-1
  sockets=("$XDG_RUNTIME_DIR"/sway-ipc.*.sock)
  export SWAYSOCK=${sockets[0]}
  test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
  test -S "$SWAYSOCK"
  dbus-update-activation-environment WAYLAND_DISPLAY SWAYSOCK XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_CONFIG_HOME
  pipewire &
  pipewire_pid=$!
  wireplumber &
  if [[ -n ${CLIPBOARD_PORTAL_BACKEND:-} ]]; then
    for ((attempt=0; attempt<100; attempt++)); do
      kill -0 "$pipewire_pid"
      if [[ -S "$XDG_RUNTIME_DIR/pipewire-0" ]]; then break; fi
      sleep .1
    done
    test -S "$XDG_RUNTIME_DIR/pipewire-0"
    # Noble's portal requires DMA-BUF. The older backend captures the Pixman output through shared memory.
    "$CLIPBOARD_PORTAL_BACKEND" -l INFO &
    portal=$!
    for ((attempt=0; attempt<100; attempt++)); do
      kill -0 "$portal"
      owner=$(dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus.NameHasOwner string:org.freedesktop.impl.portal.desktop.wlr)
      if [[ $owner == *'boolean true'* ]]; then break; fi
      sleep .1
    done
    [[ $owner == *'boolean true'* ]]
  fi
  printf '%s\n%s\n' "$DBUS_SESSION_BUS_ADDRESS" "$SWAYSOCK" > "$HOME/session-ready"
  wait "$compositor"
  exit
fi

wayland_home=$(getent passwd rdclipboard | cut -d: -f6)
export CLIPBOARD_WAYLAND_HOME="$wayland_home"
export CLIPBOARD_X11_HOME="$RUNNER_TEMP/x11-home"
export XDG_CONFIG_HOME="$CLIPBOARD_X11_HOME/.config" XDG_RUNTIME_DIR="$CLIPBOARD_X11_HOME/session"
mkdir -m 700 -p "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR"
export XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 RUSTDESK_FORCED_DISPLAY_SERVER=x11
export NO_AT_BRIDGE=1 LIBGL_ALWAYS_SOFTWARE=1

sudo -u rdclipboard -- install -d -m 700 "$wayland_home/session"
sudo install -m 700 -o rdclipboard "$script" "$wayland_home/wayland-session.sh"
bundle=${CLIPBOARD_PEER_BUNDLE:-$RUNNER_TEMP}
if ! sudo -u rdclipboard -- test -x "$bundle/desktop/usr/share/rustdesk/rustdesk"; then
  echo 'The Wayland test user cannot execute the staged RustDesk binary.' >&2
  exit 1
fi
sudo -H -u rdclipboard -- env XDG_RUNTIME_DIR="$wayland_home/session" \
  XDG_CONFIG_HOME="$wayland_home/.config" XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland \
  CLIPBOARD_PORTAL_BACKEND="${CLIPBOARD_PORTAL_BACKEND:-}" \
  dbus-run-session -- bash "$wayland_home/wayland-session.sh" wayland > "$RUNNER_TEMP/sway.log" 2>&1 &
session=$!
trap 'status=$?; if ((status)); then cat "$RUNNER_TEMP/sway.log" >&2; fi; kill "$session" 2>/dev/null || true' EXIT
cd "$suite"
dbus-run-session -- xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' \
  bash -c 'openbox >"$RUNNER_TEMP/linux-openbox.log" 2>&1 & exec /usr/bin/python3 -u linux-cases.py'
