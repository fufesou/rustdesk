"""Change the receiver's RandR output while the same Flutter viewer stays connected."""

from assertions import ADAPTIVE_SIZE, assert_native_shape, await_view_style, capture_pointer, click
from desktop import Desktop, PORT, run, wait_for
from fixture import MARKERS
from matrix import RESOLUTION_STAGES


def viewer_connection():
    result = run("ss", "-Htn", "state", "established", f"( sport = :{PORT} )",
                 text=True, capture_output=True)
    rows = result.stdout.splitlines()
    return tuple(rows[0].split()[-2:]) if len(rows) == 1 else None


def measure(session, window, label, size):
    host, viewer, case = session.host, session.viewer, session.case
    run("xrandr", "--size", f"{size[0]}x{size[1]}", env=host.env)
    output = tuple(map(int, host.xdo("getdisplaygeometry").split()))
    if output != size:
        raise AssertionError(f"Host RandR output is {output}, expected {size}")
    scene = await_view_style(viewer, window, case.view, source_size=output)
    source = host.source_cursor(case.cursor)
    actual = assert_native_shape(viewer, case, scene, source=source, shape=case.cursor)
    capture_pointer(viewer, actual, session.evidence / f"{label}-pointer.png", shape=case.cursor)
    events = click(viewer, host, scene, target=MARKERS[1][0])
    scene.save(session.evidence / f"{label}-view.png")
    actual.image.save(session.evidence / f"{label}-cursor.png")
    return {"output": output, "video_scale": scene.scales, "source": source.evidence(),
            "native": actual.evidence(), "input": events}


def live_resolution(session):
    case = session.case
    session.host = session.resources.enter_context(Desktop(
        session.directory / "receiver", "host", case.host_dpi,
        source_size=RESOLUTION_STAGES[0][1], resizable=True))
    session.start_host()
    window = session.start_viewer(case)
    session.viewer.fit_window(window, ADAPTIVE_SIZE)
    connection = wait_for("Expected one live Flutter connection to the receiver", viewer_connection)
    stages = {}
    for label, size in RESOLUTION_STAGES:
        stages[label] = measure(session, window, label, size)
        if viewer_connection() != connection:
            raise AssertionError(f"The original Flutter connection did not survive {label}")
    return {**stages, "same_connection": True}
