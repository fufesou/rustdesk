"""Replay physical-click hypotheses only on a disposable Windows runner."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
INPUTS = ROOT / "inputs/flutter/lib"
TEST = "issue16643_magic_mouse_test.dart"
MODES = ("mouse", "touch")
REPEATS = 5
LOGGED_DELAY_MS = 537
TIMER_TOLERANCE_MS = 35
FILTER_MS = 700
SERIES = ("mouse-series", "logged-series")
CONTROLS = ("no-hover", "center", "mouse-after-mixed")
PROBES = ("overlapping-touch", "same-position", "quick-offset", "split-offset",
          "after-arena-near", "after-arena-boundary", "logged-edge", "logged-series", "after-resize")
PAIR = ["left:down", "left:up"]
DOUBLE = ["down", "up", "double", "up"]
POINTER_SECTIONS = (
    ("  // iOS Magic Mouse duplicate event detection.", "  static Future<Rect?> fillRemoteCoords"),
    ("  void onPointHoverImage(", "  void onPointerPanZoomStart("),
    ("  Future<void> tap(MouseButtons", "  /// Send scroll event"),
    ("  Future<void> _sendMouseUnchecked(", "\n  }\n"),
    ("  Future<void> sendMouse(String", "\n  }\n"),
)
# Observe the foreground application's real MouseDown.Clicks, including the
# second down Windows classifies as a double click. Never infer it from timing.
WINDOW = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$window = New-Object System.Windows.Forms.Form
$window.FormBorderStyle = 'None'
$window.Bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$window.TopMost = $true
$clock = [System.Diagnostics.Stopwatch]::StartNew()
$window.add_Shown({
    $window.Activate()
    [Console]::WriteLine("ready $([System.Windows.Forms.SystemInformation]::DoubleClickTime)")
})
$window.add_MouseDown({
    param($sender, $eventArgs)
    $edge = if ($eventArgs.Clicks -eq 2) { 'double' } else { 'down' }
    [Console]::WriteLine("$edge $($eventArgs.Button) $($eventArgs.X) $($eventArgs.Y) $($clock.ElapsedMilliseconds)")
})
$window.add_MouseUp({
    param($sender, $eventArgs)
    [Console]::WriteLine("up $($eventArgs.Button) $($eventArgs.X) $($eventArgs.Y) $($clock.ElapsedMilliseconds)")
})
[System.Windows.Forms.Application]::Run($window)
"""


def section(text, start, end):
    offset = text.index(start)
    return text[offset:text.index(end, offset)]


def prepare():
    # Keep one bridge and native client. Only mount the pointer layers of
    # RemotePage, with the same Overlay, OrientationBuilder and listener order.
    flutter = rig.FLUTTER
    model = Path("models/input_model.dart")
    source = (INPUTS / model).read_text(encoding="utf-8")
    app = (flutter / "lib" / model).read_text(encoding="utf-8")
    for start, end in POINTER_SECTIONS:
        if section(source, start, end) != section(app, start, end):
            raise ValueError("Controller no longer matches " + start)
    for widget in ["gestures.dart", "remote_input.dart"]:
        path = Path("common/widgets") / widget
        (flutter / "lib" / path).write_bytes((INPUTS / path).read_bytes())
    page = (INPUTS / "mobile/pages/remote_page.dart").read_text(encoding="utf-8")
    (flutter / "test/runner_surface.dart").write_text(rig.surface(page), encoding="utf-8")
    native = flutter / "lib/native/common.dart"
    flags = native.read_text(encoding="utf-8")
    for name, value in (("IOS", "true"), ("Windows", "false")):
        flags = rig.replace_once(flags, f"is{name}_ = Platform.is{name};", f"is{name}_ = {value};")
    flags = rig.replace_once(flags, "isDesktop_ = Platform.isWindows || Platform.isMacOS || Platform.isLinux;",
                             "isDesktop_ = false;")
    native.write_text(flags, encoding="utf-8")
    # Both processes share the runner profile. An iOS receiver startup write
    # would disable keyboard and mouse input on the Windows host itself.
    server = flutter / "lib/models/server_model.dart"
    write = "bind.mainSetOption(key: kOptionEnableKeyboard, value: 'N');"
    updated = rig.replace_once(server.read_text(encoding="utf-8"), "if (isIOS) {\n      " + write,
                               "if (isIOS && !isTest) {\n      " + write)
    server.write_text(updated, encoding="utf-8")
    test = (ROOT / "flutter/test" / TEST).read_text(encoding="utf-8")
    test = rig.replace_once(test, "package:flutter_hbb/mobile/pages/remote_page.dart", "runner_surface.dart")
    test = rig.replace_once(test, "RemotePage(id: endpoint)", "const ReplaySurface()")
    (flutter / "test" / TEST).write_text(test, encoding="utf-8")


def check_inputs(row, interval):
    name = row["name"]
    inputs = [entry.split() for entry in row["inputs"]]
    count = REPEATS if name in SERIES else 1
    expected = ["mouse-down", "mouse-up"]
    if name == "overlapping-touch":
        expected = ["mouse-down", "touch-down", "mouse-up", "touch-up"]
    elif name in PROBES:
        expected += ["touch-down", "touch-up"]
    elif name == "intentional-double":
        expected *= 2
    if [e[0] for e in inputs] != expected * count:
        raise AssertionError(f"Unexpected injected events: {inputs}")
    mouse = [int(e[1]) for e in inputs if e[0] == "mouse-down"]
    touch = [int(e[1]) for e in inputs if e[0] == "touch-down"]
    if name in SERIES and any(b - a <= interval for a, b in zip(mouse, mouse[1:])):
        raise AssertionError(f"Mouse presses were too close: {inputs}")
    delays = [t - m for t, m in zip(touch, mouse)]
    if any(not 0 < delay < FILTER_MS for delay in delays):
        raise AssertionError(f"Touch outside the iOS filter window: {inputs}")
    if name in ("logged-edge", "logged-series", "after-resize"):
        if any(abs(delay - LOGGED_DELAY_MS) > TIMER_TOLERANCE_MS for delay in delays):
            raise AssertionError(f"Timing differs from the published trace: {inputs}")
    return ", ".join(map(str, delays))


def verify_isolation(trials, interval):
    last = None
    for row in trials:
        if not row["windows"]:
            continue
        first = row["windows"][0].split()
        if first[0] == "double" or (last is not None and int(first[-1]) - last <= interval):
            raise AssertionError(f"Windows double-click window overlaps trials: {row['name']}")
        last = int(row["windows"][-1].split()[-1])


def inspect_trial(row):
    name = row["name"]
    edges = [line.split() for line in row["windows"]]
    if any(len(fields) != 5 or fields[1] != "Left" for fields in edges):
        raise ValueError(f"Unexpected Windows events in {name}")
    observed = [fields[0] for fields in edges]
    clicks = sum(fields[0] in ("down", "double") for fields in edges)
    normal = ["down" if item == "double" else item for item in observed]
    if normal != ["down", "up"] * clicks or row["sent"] != PAIR * clicks:
        raise AssertionError(f"Unpaired or undelivered buttons in {name}: {row}")
    if name == "intentional-double":
        if observed != DOUBLE:
            raise AssertionError(f"Windows did not recognize the double-click control: {row}")
        return "control double"
    if name == "mouse-series" and observed != ["down", "up"] * REPEATS:
        raise AssertionError(f"Mouse-only series failed: {row}")
    if clicks == 0:
        return "missing"
    if clicks == 1:
        return "single"
    if observed == DOUBLE:
        return "Windows double"
    return f"{clicks} clicks, {observed.count('double')} double clicks"


def summarize(path, mode):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    header, trials = rows[0], rows[1:]
    if header["mode"] != mode or not header["direct"]:
        raise AssertionError("Missing direct Windows session")
    if host.EVENTS.read_text().splitlines()[0] != f"ready {header['doubleClickMs']}":
        raise AssertionError("Host and controller disagree about the double click interval")
    verify_isolation(trials, header["doubleClickMs"])
    by_name = {row["name"]: inspect_trial(row) for row in trials}
    expected = CONTROLS + ("intentional-double", "mouse-series") + PROBES
    if sorted(row["name"] for row in trials) != sorted(expected):
        raise AssertionError("Incomplete or repeated trial")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(f"\n### {mode} mode, Windows {header['host']}, double click interval {header['doubleClickMs']} ms\n",
              file=summary)
        print("Logged edge uses [the #14515 iPad trace](https://github.com/rustdesk/rustdesk/pull/14515"
              "#issuecomment-4039816623) for distance and delay. Positions and hold times are synthetic. "
              "The two series use five mouse presses spaced 1.2 s apart. After resize repeats logged edge.\n",
              file=summary)
        print("|Trial|Touch delay (ms)|Touch layers|Sent pairs|Windows events (x,y,ms)|Result|"
              "\n|---|---:|---:|---:|---|---|", file=summary)
        for row in trials:
            name = row["name"]
            events = "<br>".join(row["windows"])
            delay = check_inputs(row, header["doubleClickMs"])
            print(f"|{name}|{delay}|{row['touchLayers']}|{len(row['sent']) // len(PAIR)}|"
                  f"{events}|{by_name[name]}|", file=summary)
    if any(by_name[name] != "single" for name in CONTROLS):
        raise AssertionError(f"Mouse-only clicks failed: {by_name}")
    return {row["name"]: row["windows"] for row in trials}


def run_mode(mode):
    path = ROOT / "evidence" / (mode + ".jsonl")
    log = host.TEMP / (mode + "-client.log")
    env = dict(os.environ, RESULTS=str(path), MODE=mode, ISSUE16643="replay")
    env["PATH"] = str(Path(env["LIBRARY"]).parent) + os.pathsep + env["PATH"]
    command = ["flutter.bat", "--no-version-check", "test", "--no-pub", "--timeout", "60s",
               "-r", "expanded", f"test/{TEST}"]
    with log.open("wb") as output:
        client = subprocess.run(command, cwd=rig.FLUTTER, env=env, stdout=output,
                                stderr=subprocess.STDOUT, timeout=host.CLIENT_SECONDS)
    if path.exists():
        print(path.read_text(), flush=True)
    if client.returncode:
        password = (host.TEMP / "password").read_text()
        for line in log.read_text(errors="replace").splitlines():
            if any(tag in line for tag in ("Expected:", "Actual:", "Error:", "Exception:", "Bad state:",
                                           "was thrown", "Failed assertion", "is not true", "Timeout",
                                           "MissingPlugin", "Failed to load", "package:flutter/src/gestures/",
                                           TEST + ":", "runner_surface.dart:")):
                print(line.replace(password, "<redacted>")[:260])
        raise RuntimeError(f"Flutter failed in {mode} mode with exit {client.returncode}")
    return summarize(path, mode)


def collect():
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", WINDOW]
    with host.EVENTS.open("wb") as out, host.running(command, out) as form:
        deadline = time.monotonic() + host.STARTUP_SECONDS
        while not host.EVENTS.read_text().startswith("ready "):
            if form.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Windows click target did not start")
            time.sleep(host.POLL_SECONDS)
        return {mode: run_mode(mode) for mode in MODES}


def verify_reproduction(mouse):
    # Count the isolated double separately from clicks grouped within a series.
    if [e.split()[0] for e in mouse["split-offset"]] != DOUBLE:
        raise AssertionError("One mouse press and a delayed touch did not yield a Windows double click")
    if [e.split()[0] for e in mouse["logged-edge"]] != ["down", "up"] * 2:
        raise AssertionError("The isolated edge trace did not yield two distinct clicks")
    series = mouse["logged-series"]
    positions = {tuple(e.split()[2:4]) for name in SERIES for e in mouse[name]}
    if len(positions) != 1:
        raise AssertionError(f"The mouse series moved across targets: {positions}")
    if len(series) != len(PAIR) * 2 * REPEATS or not any(e.startswith("double ") for e in series):
        raise AssertionError("The spaced edge series did not reproduce Windows double clicks")


def main():
    prepare()
    host.configure()
    with host.running([str(host.HOST), "--server"], subprocess.DEVNULL) as server:
        host.wait_for_server(server)
        results = collect()
    verify_reproduction(results["mouse"])


if __name__ == "__main__":
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Requires a disposable GitHub Windows runner")
    sys.path.insert(0, str(ROOT / "fixture/e2e/13011"))
    import compare as host
    import run as rig

    main()
