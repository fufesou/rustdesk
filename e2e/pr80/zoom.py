"""Exercise cursor settings changed through the live Display menu."""

import csv
from dataclasses import replace
from io import BytesIO
import tomllib

from assertions import await_view_style, check_cursor, click
from desktop import case_user, run, wait_for
from fixture import MARKERS
from matrix import OVERLAY_LIVE_STAGES
from x11 import cursor_image, frame


LARGE = (920, 750)
SMALL = (780, 640)
DISPLAY_BUTTON_OFFSET = (-36, 56)
MENU_BOUNDS = (-25, 20, 230, 400)
TITLE_BAR_Y = 18
CHECKBOX_LEFT_OF_LABEL = 17
SHOW_REMOTE_CURSOR = "Show remote cursor"
ZOOM_CURSOR = "Zoom cursor"


def checkbox_position(viewer, box, label):
    with BytesIO() as image:
        frame(viewer.display, box).save(image, format="PNG")
        words = run("tesseract", "stdin", "stdout", "--psm", "6", "tsv", input=image.getvalue(),
                    capture_output=True).stdout.decode()
    labels = [row for row in csv.DictReader(words.splitlines(), delimiter="\t") if row["text"]]
    target = label.split()
    for index, first in enumerate(labels):
        words = labels[index:index + len(target)]
        if [word["text"] for word in words] != target:
            continue
        if len({(word["block_num"], word["par_num"], word["line_num"]) for word in words}) == 1:
            return (box[0] + int(first["left"]) - CHECKBOX_LEFT_OF_LABEL,
                    box[1] + int(first["top"]) + int(first["height"]) // 2)
    return None


def toggle_display(viewer, window, *, label, enabled):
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
        position = checkbox_position(viewer, box, label)
        stable = position if position == previous else None
        previous = position
        return stable

    position = wait_for(f"The Display menu did not show a stable {label} checkbox", stable_checkbox)
    viewer.xdo("mousemove", "--sync", *position, "click", 1)
    profile, = (viewer.config / "peers").glob("*.toml")
    username = case_user(viewer.role).pw_name
    wait_for(f"The controller did not save {label} = {enabled}",
             lambda: saved_toggle(username, profile, label) == enabled)
    viewer.xdo("mousemove", "--sync", center, y1 + TITLE_BAR_Y, "click", 1)


def saved_toggle(username, profile, label):
    config = run("sudo", "-n", "-u", username, "cat", profile, capture_output=True, text=True).stdout
    settings = tomllib.loads(config)
    if label == SHOW_REMOTE_CURSOR:
        return settings.get("show_remote_cursor", False)
    return settings.get("options", {}).get("zoom-cursor") == "Y"


def live_overlay(run, *, size):
    previous_show, previous_zoom = False, False
    results = {}
    with run.overlay_session(run.case, "live", show=previous_show) as window:
        viewer = run.viewer
        viewer.fit_window(window, size)
        await_view_style(viewer, window, run.case.view, source_size=run.host.size)
        for name, show, zoom in OVERLAY_LIVE_STAGES:
            try:
                if show != previous_show:
                    toggle_display(viewer, window, label=SHOW_REMOTE_CURSOR, enabled=show)
                if zoom != previous_zoom:
                    toggle_display(viewer, window, label=ZOOM_CURSOR, enabled=zoom)
                viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
                stationary = cursor_image(viewer.display).pointer
                results[name] = run.overlay_motion(window, show, stationary=stationary)
            except AssertionError as error:
                raise AssertionError(f"Live overlay {name}: {error}") from error
            previous_show, previous_zoom = show, zoom
    return results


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
                toggle_display(viewer, window, label=ZOOM_CURSOR, enabled=enabled)
            snapshot, cursor = check_cursor(viewer, replace(case, zoom=enabled), window, source=source,
                                            shape=case.cursor, evidence=evidence)
            cursor["input"] = click(viewer, host, snapshot, target=MARKERS[1][0])
        except AssertionError as error:
            raise AssertionError(f"{name}: {error}") from error
        results[name] = cursor
        previous_zoom, previous_size = enabled, size
    return results
