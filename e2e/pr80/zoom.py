"""Toggle Zoom cursor and resize one live connection through the desktop UI."""

import csv
from dataclasses import replace
from io import BytesIO
import tomllib

from assertions import check_cursor, click
from desktop import case_user, run, wait_for
from fixture import MARKERS
from x11 import frame


LARGE = (920, 750)
SMALL = (780, 640)
DISPLAY_BUTTON_OFFSET = (-36, 56)
MENU_BOUNDS = (-25, 20, 230, 400)
TITLE_BAR_Y = 18
CHECKBOX_LEFT_OF_LABEL = 17


def zoom_label(viewer, box):
    with BytesIO() as image:
        frame(viewer.display, box).save(image, format="PNG")
        words = run("tesseract", "stdin", "stdout", "--psm", "6", "tsv", input=image.getvalue(),
                    capture_output=True).stdout.decode()
    labels = [row for row in csv.DictReader(words.splitlines(), delimiter="\t") if row["text"]]
    for first, second in zip(labels, labels[1:]):
        if (first["text"], second["text"]) == ("Zoom", "cursor") and first["line_num"] == second["line_num"]:
            return (box[0] + int(first["left"]) - CHECKBOX_LEFT_OF_LABEL,
                    box[1] + int(first["top"]) + int(first["height"]) // 2)
    return None


def toggle_zoom(viewer, window, enabled):
    x1, y1, x2, _ = viewer.window_bounds(window)
    center = (x1 + x2) // 2
    x = center + DISPLAY_BUTTON_OFFSET[0]
    y = y1 + DISPLAY_BUTTON_OFFSET[1]
    viewer.xdo("mousemove", "--sync", x, y, "click", 1)
    left, top, right, bottom = MENU_BOUNDS
    box = (x + left, y + top, x + right, y + bottom)
    previous = None

    def stable_checkbox():
        nonlocal previous
        position = zoom_label(viewer, box)
        stable = position if position == previous else None
        previous = position
        return stable

    position = wait_for("The Display menu did not show a stable Zoom cursor checkbox", stable_checkbox)
    viewer.xdo("mousemove", "--sync", *position, "click", 1)
    profile, = (viewer.config / "peers").glob("*.toml")
    username = case_user(viewer.role).pw_name
    wait_for(f"The controller did not save Zoom cursor = {enabled}",
             lambda: zoom_enabled(username, profile) == enabled)
    viewer.xdo("mousemove", "--sync", center, y1 + TITLE_BAR_Y, "click", 1)


def zoom_enabled(username, profile):
    config = run("sudo", "-n", "-u", username, "cat", profile, capture_output=True, text=True).stdout
    return tomllib.loads(config).get("options", {}).get("zoom-cursor") == "Y"


def zoom_resize(run):
    viewer, host, case = run.viewer, run.host, run.case
    window = run.start_viewer(case)
    source = host.source_cursor(case.cursor)
    stages = (
        ("off-large", False, LARGE),
        ("off-small", False, SMALL),
        ("on-small", True, SMALL),
        ("on-large", True, LARGE),
        ("off-again", False, LARGE),
    )
    previous_zoom, previous_size = case.zoom, None
    results = {}
    for name, enabled, size in stages:
        if size != previous_size:
            viewer.fit_window(window, size)
        evidence = run.evidence / name
        evidence.mkdir()
        try:
            if enabled != previous_zoom:
                toggle_zoom(viewer, window, enabled)
            snapshot, cursor = check_cursor(viewer, replace(case, zoom=enabled), window, source=source,
                                            shape=case.cursor, evidence=evidence)
            cursor["input"] = click(viewer, host, snapshot, target=MARKERS[1][0])
        except AssertionError as error:
            raise AssertionError(f"{name}: {error}") from error
        results[name] = cursor
        previous_zoom, previous_size = enabled, size
    return results
