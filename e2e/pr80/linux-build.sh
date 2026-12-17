#!/usr/bin/env bash
set -euo pipefail

update_ubuntu_packages() {
  # All test packages come from Ubuntu. Other preinstalled runner feeds can return 403.
  sudo apt-get -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=- update -qq
}

install_deps() {
  update_ubuntu_packages
  sudo apt-get install -y -qq clang cmake g++ jq libaom-dev libasound2-dev libayatana-appindicator3-dev \
    libclang-dev libdbus-1-dev libdrm-dev libegl-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev \
    libgtk-3-dev libopus-dev libpam0g-dev libpulse-dev libsodium-dev libssl-dev libunwind-dev libva-dev \
    libvdpau-dev libvpx-dev libxcb-randr0-dev libxcb-shape0-dev libxcb-xfixes0-dev libxdo-dev libxfixes-dev \
    libxkbcommon-dev libxtst-dev libyuv-dev nasm ninja-build pkg-config protobuf-compiler
}

configure_codecs() {
  export SODIUM_USE_PKG_CONFIG=1 CARGO_NET_GIT_FETCH_WITH_CLI=true CARGO_INCREMENTAL=0
  mkdir -p "$RUNNER_TEMP/pr80-pkg-config"
  # Ubuntu's libyuv-dev supplies the headers and library without a .pc file.
  cat > "$RUNNER_TEMP/pr80-pkg-config/libyuv.pc" <<'EOF'
Name: libyuv
Description: libyuv from Ubuntu libyuv-dev
Version: 0
Libs: -lyuv
Cflags: -I/usr/include
EOF
  export PKG_CONFIG_PATH="$RUNNER_TEMP/pr80-pkg-config${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  pkg-config --exists libyuv vpx aom opus libsodium
}

flutter_packages() {
  local sdk
  sdk=$(dirname "$(dirname "$(realpath "$(command -v flutter)")")")
  git -C "$sdk" apply "$PWD/.github/patches/flutter_3.24.4_dropdown_menu_enableFilter.diff"
  (cd flutter && flutter pub get --enforce-lockfile)
}

build_package() {
  cd app
  configure_codecs
  flutter_packages
  cargo build --locked --lib --release --features flutter,linux-pkg-config
  DEB_ARCH=amd64 python3 ./build.py --flutter --no-drm --skip-cargo
  shopt -s nullglob
  local packages=(rustdesk-*.deb)
  [[ ${#packages[@]} == 1 && -s ${packages[0]} ]]
  dpkg-deb --fsys-tarfile "${packages[0]}" | tar -tf - > "$RUNNER_TEMP/pr80-deb-files"
  grep -Fx './usr/share/rustdesk/rustdesk' "$RUNNER_TEMP/pr80-deb-files"
  grep -Fx './usr/share/rustdesk/lib/librustdesk.so' "$RUNNER_TEMP/pr80-deb-files"
  cp "${packages[0]}" "$PR80_PEER_DIR/"
}

rust_cursor_tests() {
  local package=$1 features=$2
  local build="$RUNNER_TEMP/pr80-$package-test-build.jsonl"
  cargo test --locked --lib -p "$package" --features "$features" --no-run --message-format=json > "$build"
  local executable
  executable=$(jq -er 'select(.reason == "compiler-artifact" and .profile.test and .executable) | .executable' "$build")
  [[ -x $executable ]]
  timeout 60s "$executable" --list cursor | tee "$RUNNER_TEMP/pr80-$package-cursor-tests.txt"
  grep ': test$' "$RUNNER_TEMP/pr80-$package-cursor-tests.txt"
  timeout 60s "$executable" cursor --test-threads 1
  if [[ $package == rustdesk ]]; then
    local sandbox
    sandbox=$(mktemp -d "$RUNNER_TEMP/pr80-mutter.XXXXXXXX")
    mkdir -m 700 "$sandbox"/{runtime,config,data,cache}
    env -u DISPLAY -u WAYLAND_DISPLAY -u WAYLAND_SOCKET XDG_RUNTIME_DIR="$sandbox/runtime" \
      XDG_CONFIG_HOME="$sandbox/config" XDG_DATA_HOME="$sandbox/data" XDG_CACHE_HOME="$sandbox/cache" \
      LIBGL_ALWAYS_SOFTWARE=1 GSETTINGS_BACKEND=keyfile dbus-run-session -- \
      /usr/bin/python3 "$GITHUB_WORKSPACE/e2e/pr80/wayland_scale.py" "$executable" \
      | tee "$RUNNER_TEMP/pr80-wayland-cursor-tests.txt"
  fi
}

case "$1" in
  apt-update) update_ubuntu_packages ;;
  deps) install_deps ;;
  package) build_package ;;
  rust-tests)
    sudo apt-get install -y -qq --no-install-recommends mutter dbus-daemon libgl1-mesa-dri python3-gi
    cd app
    configure_codecs
    # Keep the extra density and replay tests, never the test branch's runtime.
    sed -n '/^mod kept_cursor_tests {$/,/^}$/p' "$GITHUB_WORKSPACE/src/client/io_loop.rs" \
      | sed 's/^mod kept_cursor_tests /mod pr80_kept_cursor_tests /' > "$RUNNER_TEMP/pr80-replay.rs"
    grep -q 'fn invalid_physical_cursor_is_reported' "$RUNNER_TEMP/pr80-replay.rs"
    printf '\n#[cfg(test)]\n' >> src/client/io_loop.rs
    cat "$RUNNER_TEMP/pr80-replay.rs" >> src/client/io_loop.rs
    cp "$GITHUB_WORKSPACE/e2e/pr80/wayland_cursor_test.rs" src/platform/linux/cursor/pr80_wayland_test.rs
    printf '\n#[cfg(all(test, feature = "drm"))]\n#[path = "cursor/pr80_wayland_test.rs"]\nmod pr80_wayland_test;\n' >> src/platform/linux/cursor.rs
    rust_cursor_tests rustdesk flutter,linux-pkg-config,drm,drm-wake
    rust_cursor_tests scrap linux-pkg-config,drm
    ;;
  flutter-tests)
    cd app
    flutter_packages
    cd flutter
    cp "$GITHUB_WORKSPACE/flutter/test/web_cursor_model_test.dart" test/
    cp "$GITHUB_WORKSPACE/flutter/test/cursor_size_test.dart" test/pr80_cursor_size_test.dart
    flutter test --no-pub --timeout 60s test/cursor_default_test.dart test/cursor_size_test.dart test/pr80_cursor_size_test.dart \
      test/cursor_replay_test.dart test/web_cursor_image_test.dart test/floating_mouse_cursor_offset_test.dart
    ;;
  *) echo "Unknown Linux cursor check: $1" >&2; exit 2 ;;
esac
