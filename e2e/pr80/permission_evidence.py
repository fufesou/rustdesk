"""Compare the forbidden cursor at the same controller DPI in both sessions."""

import re


PERMISSION_SUITES = ("permission", "permission-hidpi")


def forbidden_raster_errors(report):
    cursors = {row["suite"]: row["assertions"]["disabled"].get("cursor") for row in report
               if row["suite"] in PERMISSION_SUITES and row["status"] == "passed"}
    if len(cursors) != len(PERMISSION_SUITES):
        return []
    baseline, hidpi = (cursors[suite] for suite in PERMISSION_SUITES)
    if not isinstance(baseline, dict) or not isinstance(hidpi, dict):
        return ["Missing forbidden cursor measurements for the 100% and 200% hosts"]
    pixels = baseline.get("pixels_sha256")
    if not isinstance(pixels, str) or re.fullmatch(r"[0-9a-f]{64}", pixels) is None:
        return ["Missing forbidden cursor pixels for the 100% host"]
    fields = ("size", "hotspot", "pixels_sha256")
    if any(baseline.get(field) != hidpi.get(field) for field in fields):
        return ["The forbidden cursor's raster or hotspot changed with the host DPI"]
    return []
