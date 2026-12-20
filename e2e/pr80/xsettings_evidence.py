"""Validate the measurements produced by the XSETTINGS publication case."""

import re


def valid_click(events):
    expected = ("press", "release")
    return (isinstance(events, list) and len(events) == len(expected)
            and all(isinstance(event, dict) and event.get("event") == kind
                    and all(type(event.get(axis)) is int for axis in ("x", "y"))
                    for event, kind in zip(events, expected)))


def stage_error(stage, expected_density):
    wire = stage.get("wire")
    density = wire.get("density") if isinstance(wire, dict) else None
    if type(density) not in (int, float) or density != expected_density:
        return f"missing or incorrect wire density, expected {expected_density}"
    if not valid_click(stage.get("input")):
        return "missing receiver click"
    return None


def xsettings_error(assertions, *, expected_density):
    for label, density in (("unpublished", 0), ("published", expected_density)):
        if error := stage_error(assertions[label], density):
            return f"Invalid XSETTINGS {label} evidence: {error}"

    before, after = (assertions[stage]["wire"] for stage in ("unpublished", "published"))
    ids = before.get("cursor_id"), after.get("cursor_id")
    if any(type(value) is not int or value <= 0 for value in ids) or ids[0] != ids[1]:
        return "Missing or changed XSETTINGS cursor ID"
    pixels = before.get("pixels_sha256")
    if not isinstance(pixels, str) or re.fullmatch(r"[0-9a-f]{64}", pixels) is None or pixels != after.get("pixels_sha256"):
        return "Missing evidence that XSETTINGS publication preserved cursor pixels"
    errors = assertions["settings"].get("read_errors")
    if type(errors) is not int or errors != 0:
        return "Missing evidence of zero XSETTINGS read errors"
    return None
