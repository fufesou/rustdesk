"""Replay the iOS Flutter controller against a signed Android release on an isolated runner."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import ime
import peer_device as peer
from run import FLUTTER, ROOT, TEST, prepare, replace_once, surface

CLIENT = "android_peer_13011_test.dart"
INPUTS = ("common/widgets/gestures.dart", "common/widgets/remote_input.dart",
          "mobile/pages/remote_page.dart", "models/input_model.dart", "models/model.dart")
TEMP = ime.TEMP
VERSION = os.environ["HOST_VERSION"]
TARGET_SIZE = "900x1200"
CLIENT_TIMEOUT = 180
FOCUS_SECONDS = 1
CALIBRATION = ("120", "200")
STAGES = ("focus", "touchOnly", "touch", "pad", "pinch", "duplicate", "hold")


def observe(stage):
    if stage not in STAGES:
        raise ValueError(stage)
    path = TEMP / "observed.json"
    if stage == "focus":
        peer.open_target()
        time.sleep(FOCUS_SECONDS)
        start = len(peer.events())
        peer.shell("input", "tap", *CALIBRATION)
        expected = ["DOWN " + " ".join(CALIBRATION), "UP " + " ".join(CALIBRATION), "CLICK"]
        ime.wait_for("Independent Android tap did not reach TouchTarget",
                     lambda: peer.events()[start:] == expected)
    if not peer.target_focused():
        raise AssertionError("Android touch target is not in the foreground")
    events = peer.events()
    before = events if stage == "focus" else json.loads(path.read_text())
    if events[:len(before)] != before:
        raise AssertionError("Lost Android event history")
    path.write_text(json.dumps(events))
    print(json.dumps(events[len(before):]))


def setup():
    if peer.shell("getprop", "ro.build.version.sdk") != "31":
        raise RuntimeError("Expected Android API 31")
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    peer.prepare_receiver(VERSION)
    peer.shell("wm", "size", TARGET_SIZE)
    port = peer.share(VERSION)
    (TEMP / "password").write_text(ime.PASSWORD)
    prepare()
    native = FLUTTER / "lib/native/common.dart"
    native.write_text(replace_once(native.read_text(), "isLinux_ = Platform.isLinux;", "isLinux_ = false;"))
    common = FLUTTER / "test" / TEST
    common.write_text(replace_once(common.read_text(), "127.0.0.1:21118", f"127.0.0.1:{port}"))
    for name in (CLIENT, "issue13011_android.dart"):
        (FLUTTER / "test" / name).write_bytes((ROOT / "flutter/test" / name).read_bytes())


def replay(label):
    if label != "master":
        for name in INPUTS:
            (FLUTTER / "lib" / name).write_bytes((ROOT / label / "flutter/lib" / name).read_bytes())
    page = (FLUTTER / "lib/mobile/pages/remote_page.dart").read_text()
    (FLUTTER / "test/runner_surface.dart").write_text(surface(page))
    config = TEMP / label / "rustdesk"
    config.mkdir(parents=True)
    (config / "RustDesk2.toml").write_text("[options]\n" + ime.OFFLINE_OPTIONS)
    result = TEMP / f"{label}.txt"
    log = TEMP / f"{label}-controller.log"
    env = dict(os.environ, TRACE_DIR=str(TEMP), RESULTS=str(result), ISSUE13011="android-peer",
               XDG_CONFIG_HOME=str(config.parent), BUILD_LABEL=label, PEER_DRIVER=str(Path(__file__).resolve()),
               LD_LIBRARY_PATH=str(Path(os.environ["LIBRARY"]).parent))
    command = ["flutter", "--no-version-check", "test", "--no-pub", "--timeout", "60s",
               "-r", "expanded", f"test/{CLIENT}"]
    print(f"Controller {label} to Android {VERSION}", flush=True)
    with log.open("wb") as output:
        client = subprocess.run(command, cwd=FLUTTER, env=env, stdout=output,
                                stderr=subprocess.STDOUT, timeout=CLIENT_TIMEOUT)
    report = result.read_text() if result.exists() else ""
    print(report, flush=True)
    if client.returncode:
        for line in log.read_text(errors="replace").splitlines():
            if any(tag in line for tag in ("Expected:", "Actual:", "Error:", "Exception:", "Bad state:",
                                           "was thrown", "MissingPlugin", "Failed to load", "Timeout",
                                           CLIENT + ":", TEST + ":", "runner_surface.dart:")):
                print(line.replace(ime.PASSWORD, "<redacted>")[:240])
        raise AssertionError(f"Flutter exited with {client.returncode}")
    if not report.endswith("Completed Android receiver replay\n"):
        raise AssertionError("No completed Android replay")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or peer.SERIAL != "emulator-5554":
        raise RuntimeError("Requires the disposable hosted emulator")
    if len(sys.argv) > 1:
        observe(sys.argv[1])
        return
    setup()
    failures = []
    # Compare the original baseline, the reduced PR and its previous full detector.
    for label in ("master", "candidate", "previous"):
        try:
            replay(label)
        except AssertionError as error:
            print(f"{label}: {error}", flush=True)
            failures.append(label)
    if failures:
        raise AssertionError(f"Failed Android receiver cases: {failures}")


if __name__ == "__main__":
    main()
