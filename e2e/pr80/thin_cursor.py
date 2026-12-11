"""Check a one-pixel translucent cursor on a packaged X11 session."""

from assertions import await_view_style, click
from desktop import Desktop, wait_for
from fixture import MARKERS, THIN_ALPHA_COLORS, THIN_ALPHA_WIDTH
from x11 import cursor_image
from zoom import ZOOM_CURSOR, toggle_display


HOST_SCREEN = (1920, 900)
VIEWPORT = (640, 620)
MIN_THICKNESS_SCALE = 0.5
CURSOR_CHANNEL_TOLERANCE = 1
VIEW_SCALE_PIXEL_TOLERANCE = 1


def native_thin_cursor(viewer, scene, widths):
    target = scene.screen_point(MARKERS[0][0])
    viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
    viewer.xdo("mousemove", *target)
    last = None

    def probe():
        nonlocal last
        last = cursor_image(viewer.display)
        width, height = last.image.size
        if width not in widths or height != width or last.hotspot != (width - 1, 0):
            return None
        if last.image.getbbox() != (0, 0, width, 1):
            return None
        samples = [last.image.getpixel((width // 4, 0)), last.image.getpixel((3 * width // 4, 0))]
        if any(abs(a - b) > CURSOR_CHANNEL_TOLERANCE
               for actual, expected in zip(samples, THIN_ALPHA_COLORS) for a, b in zip(actual, expected)):
            return None
        return last, samples

    try:
        return wait_for(f"The thin cursor did not retain its visible row, color and hotspot at widths {widths}", probe)
    except AssertionError as error:
        raise AssertionError(f"{error}; last cursor: {last.evidence() if last else None}") from error


def thin_alpha_cursor(session):
    case = session.case
    viewer = session.viewer
    host = session.resources.enter_context(
        Desktop(session.directory / "receiver", "host", case.host_dpi, source_size=HOST_SCREEN))
    session.host = host
    session.start_host()
    source = host.source_cursor(case.cursor)
    window = session.start_viewer(case)
    viewer.fit_window(window, VIEWPORT)
    scene = await_view_style(viewer, window, case.view, source_size=host.size)
    if scene.ratio >= MIN_THICKNESS_SCALE:
        raise AssertionError(f"View scale {scene.ratio} did not exercise the one-pixel minimum")
    unscaled, baseline = native_thin_cursor(viewer, scene, range(THIN_ALPHA_WIDTH, THIN_ALPHA_WIDTH + 1))

    toggle_display(viewer, window, label=ZOOM_CURSOR, enabled=True)
    width = round(source.image.width * scene.ratio)
    widths = range(width - VIEW_SCALE_PIXEL_TOLERANCE, width + VIEW_SCALE_PIXEL_TOLERANCE + 1)
    scaled, samples = native_thin_cursor(viewer, scene, widths)
    events = click(viewer, host, scene, target=MARKERS[1][0])
    scaled.image.save(session.evidence / "thin-alpha.png")
    return {"source": source.evidence(), "unscaled": {"cursor": unscaled.evidence(), "pixels": baseline},
            "scaled": {"cursor": scaled.evidence(), "pixels": samples}, "video_scale": scene.ratio, "input": events}
