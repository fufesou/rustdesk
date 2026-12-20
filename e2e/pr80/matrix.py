"""Case identifiers and the first-phase acceptance check."""

from dataclasses import asdict, dataclass
from itertools import product
import json
import os
from pathlib import Path
import sys

from inputs import SOURCES, peer_input
from permission_evidence import PERMISSION_SUITES, forbidden_raster_errors, permission_error
from windows_evidence import WIN32_XOR_EVIDENCE, WIN32_XOR_SESSION_EVIDENCE
from xsettings_evidence import xsettings_error


DPIS = (100, 200)
VIEWS = ("original", "adaptive", "custom75")
CURSORS = ("custom32", "custom64")
PEERS = (("pr", "pr"), ("master", "master"), ("pr", "master"),
         ("master", "pr"), ("pr", "1.4.9"), ("1.4.9", "pr"))
HIGH_DPI_COMPAT_HOST = 200
PROTOCOL_FIXTURE = "protocol-fixture"
LEGACY_MAC = "macos-1.4.9-protocol-fixture"
DUAL_DPI = 200
OVERLAY_TARGETS = ((334, 291), (739, 463))
OVERLAY_TOLERANCE = 5
SCALE_TOLERANCE = 0.03
RESOLUTION_STAGES = (("wide", (1920, 1080)), ("compact", (1280, 960)), ("restored", (1920, 1080)))
OVERLAY_STATES = tuple((f"show-{int(show)}-zoom-{int(zoom)}", show, zoom)
                       for show, zoom in product((False, True), repeat=2))
OVERLAY_SCROLL_CASES = tuple((f"{renderer}-{style}", renderer, style)
                             for renderer, style in product(("texture", "software"), ("scrollbar", "scrolledge")))
OVERLAY_LIVE_STAGES = (
    ("hidden", False, False),
    ("shown-zoom-off", True, False),
    ("shown-zoom-on", True, True),
    ("shown-zoom-off-again", True, False),
    ("hidden-again", False, False),
)
ASSERTION_FIELDS = {
    "cold": {"first": dict},
    "compat": {"first": dict, "changed": dict, "reconnected": dict},
    "zoom": dict.fromkeys(("off-large", "off-small", "on-small", "on-large", "off-again"), dict),
    "overlay": {"states": list, "overflow": dict, "live": dict},
    "overflow": {"renderer": str, "before": list, "shifted": list, "after": list,
                 "scrolled": list, "recentred": list, "vertical": list},
    "drag": {"input": list, "destination_cursor": dict, "view_scales": list},
    "replay": {"initial": dict, "switched": dict, "replayed": dict, "sent": list,
               "native_registrations_before": int, "native_registrations_after": int},
    "dual": {"cursor": dict, "wire": dict, "input": list},
    "permission": dict.fromkeys(("enabled", "disabled", "restored"), dict),
    "thin": {"source": dict, "unscaled": dict, "scaled": dict, "video_scale": float, "input": list},
    "xsettings": dict.fromkeys(("unpublished", "published", "settings"), dict),
    "resolution": {**dict.fromkeys((name for name, _ in RESOLUTION_STAGES), dict), "same_connection": bool},
}


@dataclass(frozen=True)
class Case:
    id: str
    suite: str
    controller: str = "pr"
    host: str = "pr"
    controller_dpi: int = 100
    host_dpi: int = 100
    view: str = "adaptive"
    zoom: bool = False
    cursor: str = "custom32"


def first_phase():
    for viewer, host, view, zoom, cursor in product(DPIS, DPIS, VIEWS, (False, True), CURSORS):
        toggle = "on" if zoom else "off"
        for build in ("pr", "master"):
            yield Case(f"x11-cold-{viewer}-{host}-{view}-zoom-{toggle}-{cursor}-{build}",
                       f"cold-{viewer}-{host}", controller=build, host=build,
                       controller_dpi=viewer, host_dpi=host, view=view, zoom=zoom, cursor=cursor)
    for build, zoom in product(("pr", "master"), (False, True)):
        yield Case(f"x11-half-zoom-{int(zoom)}-{build}", "cold-100-100", controller=build, host=build,
                   view="custom50", zoom=zoom)
    for controller, host in PEERS:
        yield Case(f"x11-compat-{controller}-to-{host}", "compat", controller=controller, host=host)
    for controller, host in (("pr", "1.4.9"), ("1.4.9", "pr")):
        yield Case(f"x11-compat-{controller}-to-{host}-100-200", "compat",
                   controller=controller, host=host, host_dpi=HIGH_DPI_COMPAT_HOST)
    for view in ("adaptive", "custom75"):
        yield Case(f"x11-zoom-{view}", "zoom", host_dpi=200, view=view, cursor="custom64")
    for controller in ("pr", "1.4.9"):
        shape = "custom64" if controller == "pr" else "custom32"
        yield Case(f"x11-dual-{controller}", "dual", controller=controller, host=PROTOCOL_FIXTURE,
                   host_dpi=DUAL_DPI, zoom=True, cursor=shape)
    for view, zoom in (("original", False), ("adaptive", False), ("custom75", True)):
        yield Case(f"x11-legacy-mac-{view}", "dual", host=LEGACY_MAC, host_dpi=DUAL_DPI, view=view, zoom=zoom)
    for suite in ("overlay", "drag"):
        yield Case(f"x11-{suite}", suite)
    yield Case("x11-drag-mixed-dpi", "drag", host=PROTOCOL_FIXTURE, cursor="custom64")
    for renderer, view in product(("texture", "software"), ("custom150", "custom200")):
        yield Case(f"x11-overflow-{renderer}-{view}", f"overflow-{renderer}", view=view)
    yield Case("x11-replay", "replay", host=PROTOCOL_FIXTURE, zoom=True)
    yield Case("x11-replay-dual", "replay-dual", host=PROTOCOL_FIXTURE, zoom=True, cursor="custom64")
    yield Case("x11-keyboard-permission", "permission")
    yield Case("x11-keyboard-permission-100-200", "permission-hidpi", host_dpi=200)
    yield Case("x11-thin-alpha", "thin-alpha", cursor="thin-alpha")
    yield Case("x11-xsettings-late-publication", "xsettings", host_dpi=200)
    for zoom, controller, host in ((True, 100, 200), (False, 200, 100)):
        toggle = "on" if zoom else "off"
        yield Case(f"x11-live-resolution-zoom-{toggle}", "resolution", controller_dpi=controller,
                   host_dpi=host, zoom=zoom, cursor="custom64")


def package_versions(controller, host):
    return {controller} if host in (PROTOCOL_FIXTURE, LEGACY_MAC) else {controller, host}


def rows_for_pair(pair, dpi_pairs, reason):
    for (controller, host), view, zoom, cursor in product(dpi_pairs, VIEWS, (False, True), CURSORS):
        toggle = "on" if zoom else "off"
        yield {"id": f"gui-{pair}-{controller}-{host}-{view}-zoom-{toggle}-{cursor}",
               "status": "blocked", "reason": reason}


def desktop_matrix():
    desktop = "Requires the named physical display and an authorized test relay"
    browser = "Requires pinned Web Flutter and transport artifacts and a WebSocket test endpoint"
    for platform in ("windows", "macos", "kde"):
        yield from rows_for_pair(f"{platform}-to-physical-x11", product(DPIS, DPIS), desktop)
    for platform in ("chrome", "firefox", "safari"):
        yield from rows_for_pair(f"{platform}-to-physical-x11", product(DPIS, DPIS), browser)
    for platform in ("windows", "macos", "kde-wayland"):
        yield from rows_for_pair(f"physical-x11-to-{platform}", product(DPIS, DPIS), desktop)
    yield from rows_for_pair("windows-to-windows", ((100, 200),), desktop)
    yield from rows_for_pair("macos-to-windows", ((100, 200), (200, 200)), desktop)
    for output in ("edp-1920x1200", "hdmi-1920x1080", "edp-2560x1600"):
        yield from rows_for_pair(f"macos-to-x11-{output}", ((200, 100),), desktop)


EXTENSIONS = {
    "dpi-and-view-presets": ([1, 2], "Requires fractional DPI, additional view presets and standard shapes"),
    "live-dpi-and-output-changes": ([3, 7], "Requires movable windows and GNOME/KDE output reconfiguration"),
    "all-displays-and-drm": ([4, 6], "Requires mixed-density displays and a physical DRM cursor plane"),
    "overlay-renderers-and-scroll": ([5, 13, 14], "Requires overlay and scrolling evidence on non-X11 peers"),
    "macos-retina-legacy-and-sciter": ([8, 9], "Requires a Retina host, 1.4.9 macOS, x86 Sciter and a test relay"),
    "thin-alpha-and-predefined": ([10, 11],
                                "Requires fractional-DPI and light/dark background composition checks"),
    "win32-xor-cursor-session": ([12], "Requires a remote session with a Win32 monochrome cursor and click verification"),
    "web-cache-and-click": ([16], "Requires matching Web builds and browser endpoints"),
    "windows-7-8": ([], "Requires an isolated Windows 7/8 VM and a compatible PR package"),
    "mobile-cursor-session": ([], "Requires a matching Android APK and emulator session"),
}


def extension_matrix(candidate_source):
    session = WIN32_XOR_SESSION_EVIDENCE.get(candidate_source)
    for name, (items, reason) in EXTENSIONS.items():
        row = {"id": f"extended-{name}", "pr_items": items}
        if name == "win32-xor-cursor-session" and session:
            yield {**row, "status": "passed", "source": candidate_source, **session}
        else:
            yield {**row, "status": "blocked", "reason": reason}
    native = {"id": "extended-win32-xor-cursor-native", "pr_items": [12]}
    if evidence := WIN32_XOR_EVIDENCE.get(candidate_source):
        yield {**native, "status": "passed", "source": candidate_source, **evidence}
    else:
        yield {**native, "status": "blocked", "reason": "Requires native XOR cursor evidence for the pinned candidate"}


def result_error(result, case, *, test_commit, packages):
    if result.get("status") not in {"passed", "failed", "blocked"}:
        return "Invalid result status"
    if result.get("test_commit") != test_commit:
        return "Result was produced by a different test commit"
    mismatched = [field for field, value in case.items()
                  if type(result.get(field)) is not type(value) or result[field] != value]
    if mismatched:
        return f"Result inputs differ from the matrix: {', '.join(mismatched)}"
    if result["status"] == "passed":
        versions = package_versions(case["controller"], case["host"])
        expected = {version: packages[version] for version in versions if version in packages}
        if versions != expected.keys() or result.get("packages") != expected:
            return "Peer package manifests differ from the verified run artifacts"
        return assertion_error(case, result.get("assertions"))
    return None


def assertion_error(case, assertions):
    if not isinstance(assertions, dict):
        return "Missing assertion evidence"
    suite = case["suite"]
    fields = ASSERTION_FIELDS[suite.partition("-")[0]]
    missing = [field for field, kind in fields.items()
               if type(assertions.get(field)) is not kind or not assertions[field]]
    if missing:
        return f"Missing or invalid assertion evidence: {', '.join(missing)}"
    if suite == "overlay":
        invalid = invalid_overlay_stages(assertions)
        if invalid:
            return f"Missing or invalid overlay measurements: {', '.join(invalid)}"
    if suite.startswith("overflow-"):
        return overflow_error(case, assertions)
    if suite == "drag" and case["host"] == PROTOCOL_FIXTURE:
        for stage, side in (("before", 64), ("held_hidpi", 32), ("returned", 64), ("destination_cursor", 32)):
            if (assertions.get(stage) or {}).get("size") != [side, side]:
                return f"Missing mixed-DPI cursor at {stage}"
    if suite in PERMISSION_SUITES:
        return permission_error(assertions, host_dpi=case["host_dpi"])
    if suite == "xsettings":
        return xsettings_error(assertions, expected_density=0)
    if suite == "resolution":
        for label, size in RESOLUTION_STAGES:
            stage = assertions[label]
            native = stage.get("native") or {}
            events = {event.get("event") for event in stage.get("input", []) if isinstance(event, dict)}
            if (stage.get("output") != list(size) or not finite_point(stage.get("video_scale"))
                    or not finite_point(native.get("size")) or not finite_point(native.get("hotspot"))
                    or not {"press", "release"}.issubset(events)):
                return f"Missing live display, cursor or click evidence at {label}"
    return None


def overflow_error(case, assertions):
    if assertions["renderer"] != case["suite"].removeprefix("overflow-"):
        return "Unexpected overlay renderer"
    before, shifted, after = (assertions[name] for name in ("before", "shifted", "after"))
    if not all(map(finite_point, (before, shifted, after))) or not (
            shifted[0] < before[0] < after[0] and shifted[1] < before[1] and after[1] < before[1]):
        return "Missing two-axis scroll or horizontal recentering"
    scale = int(case["view"].removeprefix("custom")) / 100
    for phase in ("scrolled", "recentred", "vertical"):
        points = assertions[phase]
        if not valid_overlay_stage(points, visible=True):
            return f"Missing or misaligned custom overlay at {phase}"
        for point in points:
            if not finite_point(point.get("video_scale")) or any(
                    abs(value - scale) > SCALE_TOLERANCE for value in point["video_scale"]):
                return f"Unexpected video scale at {phase}"
    return None


def invalid_overlay_stages(assertions):
    states, overflow, live = (assertions[key] for key in ("states", "overflow", "live"))
    invalid = [name for name, visible, _ in OVERLAY_LIVE_STAGES
               if not valid_overlay_stage(live.get(name), visible=visible)]
    for name, visible, _ in OVERLAY_STATES:
        stages = [entry for entry in states if isinstance(entry, dict) and entry.get("state") == name]
        if len(stages) != 1 or not all(valid_overlay_stage(stages[0].get(phase), visible=visible)
                                      for phase in ("small", "expanded")):
            invalid.append(name)
    for name, renderer, _ in OVERLAY_SCROLL_CASES:
        entry = overflow.get(name)
        if not isinstance(entry, dict) or entry.get("renderer") != renderer or not all(
                valid_overlay_stage(entry.get(phase), visible=True) for phase in ("scrolled", "recentred")):
            invalid.append(name)
    return invalid


def valid_overlay_stage(measurements, *, visible):
    return (isinstance(measurements, list) and len(measurements) == len(OVERLAY_TARGETS)
            and all(valid_overlay_measurement(proof, target=target, visible=visible)
                    for proof, target in zip(measurements, OVERLAY_TARGETS)))


def valid_overlay_measurement(proof, *, target, visible):
    if not isinstance(proof, dict) or proof.get("visible") is not visible:
        return False
    if proof.get("host_target") != list(target):
        return False
    if not visible:
        return True
    expected, measured = proof.get("expected_hotspot"), proof.get("measured_hotspot")
    return (finite_point(expected) and finite_point(measured)
            and all(value - OVERLAY_TOLERANCE <= actual <= value + OVERLAY_TOLERANCE
                    for value, actual in zip(expected, measured)))


def finite_point(point):
    return (isinstance(point, list) and len(point) == 2
            and all(type(value) in (int, float) and abs(value) < float("inf") for value in point))


def acceptance(directory, *, test_commit, packages):
    expected = {case.id: asdict(case) for case in first_phase()}
    results = {key: [] for key in expected}
    errors = []
    for path in sorted(directory.glob("*/results.json")):
        for result in json.loads(path.read_text()):
            key = result["id"]
            if key not in expected:
                errors.append(f"Unexpected result: {key}")
                continue
            results[key].append(result)
    report = []
    for key, entries in results.items():
        if len(entries) != 1:
            reason = f"Expected one result, received {len(entries)}"
        else:
            reason = result_error(entries[0], expected[key], test_commit=test_commit, packages=packages)
        if reason is None:
            report.append(entries[0])
        else:
            report.append({**expected[key], "status": "missing" if not entries else "failed", "reason": reason})
    errors.extend(forbidden_raster_errors(report))
    return report, errors


def write_report(evidence, output, package_directory):
    test_commit = os.environ["GITHUB_SHA"]
    packages, package_errors = {}, []
    for version in SOURCES:
        try:
            _, packages[version] = peer_input(package_directory, version)
        except (OSError, ValueError, KeyError) as error:
            package_errors.append(f"Cannot verify the {version} package ({type(error).__name__}): {error}")
    report, errors = acceptance(evidence, test_commit=test_commit, packages=packages)
    pr_items = {"permission": [15], "permission-hidpi": [15], "thin-alpha": [10, 11]}
    for row in report:
        if row["suite"] in pr_items:
            row["pr_items"] = pr_items[row["suite"]]
    errors.extend(package_errors)
    counts = {status: sum(item["status"] == status for item in report)
              for status in ("passed", "failed", "blocked", "missing")}
    extra = [*desktop_matrix(), *extension_matrix(SOURCES["pr"])]
    output.write_text(json.dumps({"test_commit": test_commit, "required": report,
                                 "extended": extra, "counts": counts, "errors": errors}, indent=2) + "\n")
    summary = f"Required X11 cases ({len(report)}) · " + " · ".join(f"{key} {n}" for key, n in counts.items())
    print(summary)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a") as file:
            file.write(f"## PR 80 cursor E2E\n\n{summary}\n\nPhysical and extended cases: {len(extra)}.\n\n")
            for item in report:
                if item["status"] != "passed":
                    file.write(f"- `{item['id']}` {item['status']} · {item.get('reason', 'see suite evidence')}\n")
            for error in errors:
                file.write(f"- {error}\n")
    return int(counts["passed"] != len(report) or bool(errors))


if __name__ == "__main__":
    raise SystemExit(write_report(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
