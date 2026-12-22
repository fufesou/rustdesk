#!/usr/bin/env bash
set -euo pipefail

bundle=$(mktemp -d /tmp/rd534.XXXXXXXX)
chmod 0755 "$bundle"
echo "BUNDLE=$bundle" >> "$GITHUB_ENV"
cd "$bundle"

build="repos/$GITHUB_REPOSITORY/actions/runs/$LINUX_BUILD"
gh api "$build" | jq -e --arg sha "$SOURCE" \
  '.head_sha == $sha and .path == ".github/workflows/flutter-ci.yml"'
gh api "$build/jobs?per_page=100" | jq -e \
  'any(.jobs[]; (.name | endswith("build rustdesk linux x86_64-unknown-linux-gnu")) and .conclusion == "success")'
gh run download "$LINUX_BUILD" -R "$GITHUB_REPOSITORY" -p 'rustdesk-*-x86_64.deb' -D packages
mapfile -t files < <(find packages -name '*.deb' -type f)
[[ ${#files[@]} == 1 ]]
dpkg-deb -x "${files[0]}" source
{
  echo "Runner $ImageOS $ImageVersion · build $LINUX_BUILD · source $SOURCE"
  echo
  sha256sum "${files[0]}"
} >> "$GITHUB_STEP_SUMMARY"

for version in "$HOST_VERSION" "$VIEWER_VERSION"; do
  case "$version" in
    source) continue ;;
    1.2.3) hash=bfa6ba63b2745ace87b2cdd4900de59dca339272a8fdf60a80f1702036b71178 ;;
    1.4.2) hash=e5b8a1bb3ea697716263c9309c79db667aedb3e024400dc3d07f5aaa0edfb907 ;;
    1.5.5) hash=351ad84e10042e061170287ef5332c9fd8d2c8a41596441ea1fefbc452f4f26f ;;
    *) echo "Unknown release $version" >&2; exit 1 ;;
  esac
  deb="rustdesk-$version-x86_64.deb"
  gh release download "$version" -R rustdesk/rustdesk -p "$deb"
  echo "$hash  $deb" | sha256sum -c
  sha256sum "$deb" >> "$GITHUB_STEP_SUMMARY"
  dpkg-deb -x "$deb" "$version"
done

sudo apt-get update -qq
sudo apt-get -qq -y satisfy "$(dpkg-deb -f "${files[0]}" Depends)"
sudo apt-get -qq -y install xvfb xauth wmctrl xdotool openbox dbus-x11 pulseaudio pulseaudio-utils \
  libayatana-appindicator3-1 libegl1 libgl1-mesa-dri iproute2
if [[ $VIEWER_VERSION == 1.2.3 || $VIEWER_VERSION == 1.4.2 ]]; then
  sudo apt-get -qq -y install imagemagick tesseract-ocr tesseract-ocr-eng
  install -m 0644 "$GITHUB_WORKSPACE/e2e/issue534/legacy_menu.py" "$bundle/"
fi
for version in source 1.2.3 1.4.2 1.5.5; do
  if [[ $version != "$HOST_VERSION" && $version != "$VIEWER_VERSION" ]]; then continue; fi
  location=share
  if [[ $version == 1.2.3 ]]; then location=lib; fi
  binary="$bundle/$version/usr/$location/rustdesk/rustdesk"
  [[ -x "$binary" ]] || { echo "Missing $version executable at $binary" >&2; exit 1; }
  ln -s "$binary" "$bundle/$version/peer"
  ldd "$binary" | awk '/not found/ {print; missing=1} END {exit missing}'
done
