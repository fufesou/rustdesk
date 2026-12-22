#!/usr/bin/env bash
set -euo pipefail

[[ $GITHUB_ACTIONS == true && $(git -C app rev-parse HEAD) == "$VIEWER_SOURCE" ]]
export JAVA_HOME="$JAVA_HOME_17_X64"
export PATH="$JAVA_HOME/bin:$PATH"
export GRADLE_USER_HOME="$RUNNER_TEMP/rd534-gradle"
mkdir -p "$GRADLE_USER_HOME/init.d"
# Use the same Maven Central mirror as the pr17002 Android runner.
cat > "$GRADLE_USER_HOME/init.d/rd534-central.gradle" <<'GRADLE'
def central = URI.create('https://maven-central.storage-download.googleapis.com/maven2/')
def configureCentral = { repositories ->
    repositories.withType(MavenArtifactRepository).configureEach { repository ->
        if (repository.url?.host in ['repo.maven.apache.org', 'jcenter.bintray.com']) {
            repository.url = central
        }
    }
}
gradle.beforeSettings { settings ->
    configureCentral(settings.dependencyResolutionManagement.repositories)
    configureCentral(settings.pluginManagement.repositories)
}
gradle.beforeProject { project ->
    configureCentral(project.repositories)
    configureCentral(project.buildscript.repositories)
}
GRADLE

cargo metadata --manifest-path app/Cargo.toml --locked --format-version 1 > "$RUNNER_TEMP/cargo-metadata.json"
sdk=$(dirname "$(dirname "$(command -v flutter)")")
git -C "$sdk" apply "$PWD/app/.github/patches/flutter_3.24.4_dropdown_menu_enableFilter.diff"
cd app/flutter
flutter pub get --enforce-lockfile
sed -i 's/signingConfigs.release/signingConfigs.debug/' android/app/build.gradle
sed -i 's/-Xmx1024M/-Xmx2g/' android/gradle.properties
jni=android/app/src/main/jniLibs/x86_64
mkdir -p "$jni"
cp "$RUNNER_TEMP/native/liblibrustdesk.so" "$jni/librustdesk.so"
cp "$NDK/toolchains/llvm/prebuilt/linux-x86_64/sysroot/usr/lib/x86_64-linux-android/libc++_shared.so" "$jni/"
flutter build apk --release --target-platform android-x64 --split-per-abi
cp build/app/outputs/flutter-apk/app-x86_64-release.apk "$RUNNER_TEMP/rustdesk.apk"
{
  echo
  echo "Android 14 x86_64 $RECEIVER · build $VIEWER_BUILD · receiver $VIEWER_SOURCE"
  echo
  sha256sum "$RUNNER_TEMP/rustdesk.apk" "$jni/librustdesk.so"
} >> "$GITHUB_STEP_SUMMARY"
