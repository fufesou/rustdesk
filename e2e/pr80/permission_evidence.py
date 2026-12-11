"""Validate permission changes and compare the forbidden cursor across host DPIs."""

import re

from xsettings_evidence import valid_click


PERMISSION_SUITES = ("permission", "permission-hidpi")
FORBIDDEN_RASTER = ([32, 32], [0, 0])


def raster(cursor):
    if not isinstance(cursor, dict):
        return None
    size, hotspot, pixels = (cursor.get(field) for field in ("size", "hotspot", "pixels_sha256"))
    if not all(isinstance(pair, list) and len(pair) == 2 and all(type(value) is int for value in pair)
               for pair in (size, hotspot)):
        return None
    if any(not 0 <= coordinate < side for coordinate, side in zip(hotspot, size)):
        return None
    if not isinstance(pixels, str) or re.fullmatch(r"[0-9a-f]{64}", pixels) is None:
        return None
    return size, hotspot, pixels


def permission_error(assertions, *, host_dpi):
    disabled = assertions["disabled"]
    denied = disabled.get("receiver_input_events")
    if type(denied) is not int or denied != 0:
        return "Missing evidence that the receiver rejected the click while permission was disabled"
    forbidden = raster(disabled.get("cursor"))
    if forbidden is None or forbidden[:2] != FORBIDDEN_RASTER:
        return "Missing or invalid forbidden cursor measurements"
    for stage in ("enabled", "restored"):
        if not valid_click(assertions[stage].get("input")):
            return f"Missing or invalid {stage} click"
    enabled = raster(assertions["enabled"].get("cursor"))
    if enabled is None or enabled != raster(assertions["restored"].get("cursor")):
        return "Missing or different enabled and restored cursor rasters"
    if host_dpi > 100:
        return hidpi_wire_error(assertions, expected_density=host_dpi / 100)
    return None


def hidpi_wire_error(assertions, *, expected_density):
    wire = assertions.get("wire")
    outer = wire.get("outer") if isinstance(wire, dict) else None
    density = outer.get("density") if isinstance(outer, dict) else None
    if type(density) not in (int, float) or density != expected_density:
        return f"Missing or incorrect permission wire density, expected {expected_density}"
    source = raster(assertions.get("source"))
    if source is None or source != raster(outer):
        return "Missing evidence that the wire cursor matched the HiDPI source raster"
    return None


def forbidden_raster_errors(report):
    cursors = {row["suite"]: raster(row["assertions"]["disabled"].get("cursor")) for row in report
               if row["suite"] in PERMISSION_SUITES and row["status"] == "passed"}
    if len(cursors) != len(PERMISSION_SUITES):
        return []
    baseline, hidpi = (cursors[suite] for suite in PERMISSION_SUITES)
    if baseline is None or hidpi is None:
        return ["Missing forbidden cursor measurements for the 100% and 200% hosts"]
    if baseline != hidpi:
        return ["The forbidden cursor's raster or hotspot changed with the host DPI"]
    return []
