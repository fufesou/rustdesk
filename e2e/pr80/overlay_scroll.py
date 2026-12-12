"""Measure the painted cursor through X11 scrollbar and edge scrolling."""

from dataclasses import replace
import subprocess

from assertions import await_view_style, click, styled_scene
from desktop import BORDER, POLL_SECONDS, SETUP_TIMEOUT, case_user, wait_for
from matrix import OVERLAY_SCROLL_CASES
from x11 import cursor_image, frame


OVERLAY_FULL = (1150, 780)
OVERLAY_OVERFLOW = (770, 780)
SCROLLBAR_INSET = 12
SCROLLBAR_END_INSET = 40
SCROLLBAR_COLOR = (158, 158, 158)
EDGE_INSET = 68
MIN_SCROLL_MOVEMENT = 4
CLIPPED_WIDTH = 220
CLIPPED_HEIGHT = 150
CENTER_MARGIN = 60
RENDER_LOG_PREFIX = "use texture render: "


def active_renderer(viewer):
    log_dir = viewer.directory / "home" / ".local/share/logs"
    username = case_user(viewer.role).pw_name
    result = subprocess.run(("sudo", "-n", "-u", username, "grep", "-rhoe",
                             f"{RENDER_LOG_PREFIX}\\(true\\|false\\)$", "--include=*.log", log_dir),
                            capture_output=True, text=True, timeout=SETUP_TIMEOUT)
    if result.returncode == 1:
        return None
    result.check_returncode()
    observed = {line.removeprefix(RENDER_LOG_PREFIX) for line in result.stdout.splitlines()}
    if len(observed) != 1:
        raise AssertionError("The controller logged conflicting renderer states")
    return "texture" if observed == {"true"} else "software"


def scrolling_overlay(run):
    case = replace(run.case, view="original")
    results = {}
    for label, renderer, mode in OVERLAY_SCROLL_CASES:
        try:
            with run.overlay_session(case, label, show=True, texture_render=renderer == "texture",
                                     scroll_style=mode) as window:
                observed = wait_for("The controller did not report the active renderer", lambda: active_renderer(run.viewer))
                if observed != renderer:
                    raise AssertionError(f"Expected {renderer} renderer, observed {observed}")
                results[label] = {"renderer": observed, **check_scroll(run, window, mode=mode)}
        except AssertionError as error:
            raise AssertionError(f"Overlay {label}: {error}") from error
    return results


def check_scroll(run, window, *, mode):
    viewer, host = run.viewer, run.host
    viewer.fit_window(window, OVERLAY_OVERFLOW)
    before = await_view_style(viewer, window, "original")
    if before.image.width >= host.size[0]:
        raise AssertionError("The initial viewport did not overflow horizontally")
    if mode == "scrollbar":
        shifted = drag_scrollbar(viewer, window, before)
    else:
        shifted = edge_scroll(run, window, before)
    viewer.xdo("mousemove", "--sync", viewer.size[0] - 1, viewer.size[1] - 1)
    stationary = cursor_image(viewer.display).pointer
    scrolled = run.overlay_motion(window, True, stationary=stationary)
    viewer.fit_window(window, OVERLAY_FULL)
    after = await_view_style(viewer, window, "original")
    if after.image.width < host.size[0] or after.image.height < host.size[1]:
        raise AssertionError("The expanded viewport did not remove overflow on both axes")
    recentred = run.overlay_motion(window, True, stationary=stationary)
    return {"original_markers": before.points, "scrolled_markers": shifted.points,
            "recentred_markers": after.points, "scrolled": scrolled, "recentred": recentred}


def custom_scroll(run):
    case = run.case
    renderer = case.suite.removeprefix("overflow-")
    with run.overlay_session(case, case.id, show=True, texture_render=renderer == "texture") as window:
        viewer = run.viewer
        observed = wait_for("The controller did not report the active renderer", lambda: active_renderer(viewer))
        if observed != renderer:
            raise AssertionError(f"Expected {renderer} renderer, observed {observed}")
        scale = int(case.view.removeprefix("custom")) / 100
        width, height = (round(side * scale) for side in run.host.size)
        clipped_height = min(height - CLIPPED_HEIGHT, viewer.size[1] - 2 * BORDER)
        viewer.fit_window(window, (width - CLIPPED_WIDTH, clipped_height))
        before = await_view_style(viewer, window, case.view)
        if before.image.width >= width or before.image.height >= height:
            raise AssertionError("The custom view must initially overflow on both axes")
        across = drag_scrollbar(viewer, window, before, view=case.view)
        shifted = drag_scrollbar(viewer, window, across, view=case.view, vertical=True)
        viewer.xdo("mousemove", "--sync", viewer.size[0] - 1, viewer.size[1] - 1)
        stationary = cursor_image(viewer.display).pointer
        scrolled = run.overlay_motion(window, True, stationary=stationary)
        viewer.fit_window(window, (width + 2 * CENTER_MARGIN, clipped_height))
        after = await_view_style(viewer, window, case.view)
        if after.image.width <= width or after.image.height >= height:
            raise AssertionError("Only horizontal overflow should disappear")
        centred = run.overlay_motion(window, True, stationary=stationary)
        # Removing the horizontal scrollbar rebuilds the remaining scroll view.
        vertical = drag_scrollbar(viewer, window, after, view=case.view, vertical=True)
        viewer.xdo("mousemove", "--sync", *stationary)
        return {"renderer": observed, "scrolled": scrolled, "recentred": centred,
                "vertical": run.overlay_motion(window, True, stationary=stationary),
                "before": before.points[0], "shifted": shifted.points[0], "after": vertical.points[0]}


def shifted_scene(viewer, window, before, *, view="original", axis=0):
    current = styled_scene(viewer, window, view)
    if current and before.points[0][axis] - current.points[0][axis] > MIN_SCROLL_MOVEMENT:
        return current
    return None


def edge_scroll(run, window, before):
    viewer, host = run.viewer, run.host
    _, y1, x2, y2 = before.box
    mid_y = (y1 + y2) // 2
    click(viewer, host, before, target=tuple(axis // 2 for axis in host.size))
    viewer.xdo("mousemove", "--sync", x2 - EDGE_INSET, mid_y)
    return wait_for("Approaching the right edge did not scroll the video",
                    lambda: shifted_scene(viewer, window, before))


def drag_scrollbar(viewer, window, before, *, view="original", vertical=False):
    axis = 1 if vertical else 0
    direction = "vertical" if vertical else "horizontal"
    lower, upper = before.box[axis], before.box[axis + 2]
    track = before.box[3 - axis] - SCROLLBAR_INSET
    middle, end = (lower + upper) // 2, upper - SCROLLBAR_END_INSET

    def point(position, offset=0):
        return (track + offset, position) if vertical else (position, track + offset)

    # Give Flutter separate frames for entering the window, hovering and dragging.
    viewer.xdo("mousemove", "--sync", *point(middle, SCROLLBAR_INSET // 2), "sleep", POLL_SECONDS)
    x, y = point(middle)
    viewer.xdo("mousemove", "--sync", x, y)
    thumb = (x, y, x + 1, y + 1)
    wait_for(f"The {direction} scrollbar did not appear on hover",
             lambda: frame(viewer.display, thumb).getpixel((0, 0)) == SCROLLBAR_COLOR)
    viewer.xdo("mousedown", 1, "mousemove", "--sync", *point((middle + end) // 2), "sleep", POLL_SECONDS)
    try:
        viewer.xdo("mousemove", "--sync", *point(end))
        return wait_for(f"Dragging the {direction} scrollbar did not move the video markers",
                        lambda: shifted_scene(viewer, window, before, view=view, axis=axis))
    finally:
        viewer.xdo("mouseup", 1)
