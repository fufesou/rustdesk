"""Read only the mouse-button messages captured by the Android test entry point."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

APP = "com.carriez.flutter_hbb"
TEMP = Path(os.environ["RUNNER_TEMP"])
TEST_DIR = TEMP / "relative"
TIMEOUT = 60
SEQUENCES = {("absolute", "up"), ("absolute", "cancel"), ("relative", "up"), ("relative", "cancel")}
EXPECTED = ["down left", "up left"]


def adb(*args):
    return subprocess.run(["adb", *args], capture_output=True, text=True,
                          check=True, timeout=TIMEOUT).stdout.strip()


def run_probe(label):
    apk = TEMP / f"probe-{label}.apk"
    with apk.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    adb("install", "--no-incremental", "-t", "-r", "-g", str(apk))
    adb("shell", "am", "force-stop", APP)
    adb("shell", "am", "start", "-W", "-n", APP + "/.MainActivity")
    pid = adb("shell", "pidof", APP)
    if not pid.isdigit():
        raise AssertionError("Expected exactly one controller process")
    until = time.monotonic() + TIMEOUT
    while time.monotonic() < until:
        lines = adb("logcat", "-d", "--pid=" + pid, "-v", "raw", "-s", "flutter:I").splitlines()
        for line in lines:
            missing = re.search(r"UnimplementedError: ([a-zA-Z_]+)", line)
            if missing:
                raise AssertionError(f"Missing test binding for {missing[1]}")
            if "Unhandled Exception:" in line:
                raise AssertionError(f"{label} emitted an unhandled Flutter exception")
        if "RD_BUTTON done" in lines:
            return digest, read_results(lines)
        time.sleep(1)
    raise AssertionError(f"{label} did not complete the four pointer sequences")


def read_results(lines):
    results = {}
    for line in lines:
        if not line.startswith("RD_BUTTON ") or line == "RD_BUTTON done":
            continue
        _, mode, terminal, encoded = line.split(" ", 3)
        events = json.loads(encoded)
        key = mode, terminal
        if key in results or not isinstance(events, list) or not set(events) <= set(EXPECTED):
            raise AssertionError("Unexpected or repeated mouse trace")
        if events[:1] != EXPECTED[:1]:
            raise AssertionError(f"No initial left press in {mode} {terminal}")
        results[key] = events
    if results.keys() != SEQUENCES:
        raise AssertionError("Incomplete pointer matrix")
    return results


def main():
    TEST_DIR.mkdir()
    adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
    adb("shell", "wm", "dismiss-keyguard")
    failures = []
    with (TEST_DIR / "buttons.jsonl").open("x") as out:
        for label in ("master", "candidate"):
            digest, results = run_probe(label)
            for (mode, terminal), events in results.items():
                ok = events == EXPECTED
                status = "PASS" if ok else "FAIL"
                if not ok and (label == "candidate" or terminal == "up"):
                    failures.append(f"{label} {mode} {terminal}")
                row = dict(build=label, mode=mode, terminal=terminal, messages=events,
                           result=status, apk=digest)
                print(json.dumps(row), file=out, flush=True)
                print(label, mode, terminal, events, status, flush=True)
    if failures:
        raise AssertionError("Unbalanced buttons in " + ", ".join(failures))


if __name__ == "__main__":
    main()
