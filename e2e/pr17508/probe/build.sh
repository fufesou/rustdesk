#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
out=$(mktemp -d)
platform="$ANDROID_HOME/platforms/android-34/android.jar"
tools=$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -1)
test -f "$platform"
mkdir "$out/classes" "$out/dex"
javac -source 8 -target 8 -classpath "$platform" -d "$out/classes" "$src/Probe.java"
jar cf "$out/classes.jar" -C "$out/classes" .
"$tools/d8" --min-api 23 --lib "$platform" --output "$out/dex" "$out/classes.jar"
"$tools/aapt2" link -I "$platform" --manifest "$src/AndroidManifest.xml" -o "$out/base.apk"
zip -q -j "$out/base.apk" "$out/dex/classes.dex"
"$tools/zipalign" -f 4 "$out/base.apk" "$out/aligned.apk"
QA_STORE_PASS=$(openssl rand -hex 20)
export QA_STORE_PASS
keytool -genkeypair -keystore "$out/probe.jks" -storepass:env QA_STORE_PASS -keypass:env QA_STORE_PASS \
  -alias probe -keyalg RSA -keysize 2048 -validity 2 -dname 'CN=RustDesk Clipboard QA'
"$tools/apksigner" sign --ks "$out/probe.jks" --ks-pass env:QA_STORE_PASS --out "$1" "$out/aligned.apk"
