"""Exercise the packaged connection manager's keyboard and mouse permission."""

from contextlib import contextmanager
import time

from assertions import ADAPTIVE_SIZE, assert_native_shape, await_view_style, click
from desktop import Desktop, case_user, run, wait_for
from fixture import MARKER_HALF_SIZE, MARKERS, SURFACE_FILE
from protocol import observe
from x11 import FLUSH, INT, PTR, X11, XID, bind, color_bounds, connection, cursor_image, frame
from zoom import checkbox_position


HOST_SCREEN = (1280, 720)
LOGIN_UNIT = "pr80-permission-host"
KEYBOARD_TILE = (49, 46)
TILE_SAMPLE_RADIUS = 16
TILE_BACKGROUND = {True: (0, 113, 255), False: (97, 97, 97)}
FORBIDDEN_SIZE = (32, 32)
FORBIDDEN_HOTSPOT = (0, 0)
FORBIDDEN_RED = (216, 30, 6, 255)
FORBIDDEN_ARTWORK = ((10, 2), (15, 8), (6, 18))
REMOTE_CLICK_QUIET_SECONDS = 0.25
DENIED_CLICK_SECONDS = 1.0
LOWER_WINDOW = bind(X11, "XLowerWindow", INT, PTR, XID)


@contextmanager
def graphical_login(host):
    # On a runner without a seat, the server waits in prelogin before opening the connection manager.
    user = case_user(host.role).pw_name
    run("sudo", "-n", "systemd-run", "--collect", f"--unit={LOGIN_UNIT}", f"--uid={user}",
        "--property=PAMName=login", "--setenv=XDG_SESSION_TYPE=x11", f"--setenv=DISPLAY={host.display}",
        "/usr/bin/sleep", "infinity")
    try:
        wait_for("The host X11 login did not become active", lambda: active_login(user))
        yield
    finally:
        run("sudo", "-n", "systemctl", "stop", LOGIN_UNIT)


def active_login(user):
    rows = run("loginctl", "list-sessions", "--no-legend", capture_output=True, text=True).stdout
    for session, _, name, *_ in map(str.split, rows.splitlines()):
        if name != user:
            continue
        values = run("loginctl", "show-session", session, "-p", "State", "-p", "Type",
                     capture_output=True, text=True).stdout.splitlines()
        if {"State=active", "Type=x11"}.issubset(values):
            return True
    return False


def lower_fixture(host):
    # The receiver fixture bypasses the window manager and otherwise covers the connection manager.
    window = int((host.directory / SURFACE_FILE).read_text())
    with connection(host.display) as display:
        LOWER_WINDOW(display, window)
        FLUSH(display)


def keyboard_tile(host, window, enabled):
    box = host.window_bounds(window)
    heading = checkbox_position(host, box, "Permissions")
    if heading is None:
        return None
    left, below_heading = KEYBOARD_TILE
    x, y = box[0] + left * host.density, heading[1] + below_heading * host.density
    radius = TILE_SAMPLE_RADIUS * host.density
    sample = frame(host.display, (x - radius, y - radius, x + radius, y + radius))
    return (x, y) if color_bounds(sample, TILE_BACKGROUND[enabled], tolerance=0) else None


def toggle_keyboard(host, window, *, enabled):
    position = wait_for(f"The connection manager did not show keyboard permission = {not enabled}",
                        lambda: keyboard_tile(host, window, not enabled))
    host.xdo("mousemove", "--sync", *position, "click", 1, "mousemove", "--sync", *MARKERS[1][0])
    wait_for(f"The connection manager did not switch keyboard permission to {enabled}",
             lambda: keyboard_tile(host, window, enabled))


def prepare_manager(host, window):
    lower_fixture(host)
    wait_for("The connection manager did not draw the enabled keyboard permission",
             lambda: keyboard_tile(host, window, True))
    left, _, right, _ = host.window_bounds(window)
    clear_of_markers = MARKERS[1][0][0] + MARKER_HALF_SIZE
    if left <= clear_of_markers:
        host.xdo("windowmove", window, host.size[0] - (right - left), 0)
    wait_for("The connection manager still covers the receiver's click target",
             lambda: host.window_bounds(window)[0] > clear_of_markers)


def forbidden_cursor(viewer):
    cursor = cursor_image(viewer.display)
    if cursor.image.size != FORBIDDEN_SIZE or cursor.hotspot != FORBIDDEN_HOTSPOT:
        return None
    return cursor if all(cursor.image.getpixel(point) == FORBIDDEN_RED for point in FORBIDDEN_ARTWORK) else None


def blocked_click(session, scene, manager):
    host = session.host
    toggle_keyboard(host, manager, enabled=False)
    viewer = session.viewer
    viewer.xdo("mousemove", "--sync", *scene.screen_point(MARKERS[0][0]))
    disabled = wait_for("The controller did not show the forbidden cursor", lambda: forbidden_cursor(viewer))
    host.source_cursor(session.case.cursor)
    start = len(host.input_events())
    viewer.xdo("click", 1)
    time.sleep(DENIED_CLICK_SECONDS)
    if host.input_events()[start:]:
        raise AssertionError("The receiver accepted a click after revoking keyboard and mouse permission")
    disabled.image.save(session.evidence / "forbidden.png")
    return {"cursor": disabled.evidence(), "receiver_input_events": 0}


def observe_permission(session, window, manager):
    viewer, host, case = session.viewer, session.host, session.case
    viewer.fit_window(window, ADAPTIVE_SIZE)
    scene = await_view_style(viewer, window, case.view, source_size=host.size)
    source = host.source_cursor(case.cursor)
    before = assert_native_shape(viewer, case, scene, source=source, shape=case.cursor)
    input_before = click(viewer, host, scene, target=MARKERS[1][0])
    # The connection manager ignores its buttons just after remote mouse input.
    time.sleep(REMOTE_CLICK_QUIET_SECONDS)
    disabled = blocked_click(session, scene, manager)
    toggle_keyboard(host, manager, enabled=True)
    after = assert_native_shape(viewer, case, scene, source=source, shape=case.cursor)
    if before.image.tobytes() != after.image.tobytes() or before.hotspot != after.hotspot:
        raise AssertionError("Restoring permission did not restore the original raster and hotspot")
    input_after = click(viewer, host, scene, target=MARKERS[1][0])
    result = {"enabled": {"cursor": before.evidence(), "input": input_before}, "disabled": disabled,
              "restored": {"cursor": after.evidence(), "input": input_after}}
    if host.density > 1:
        result["source"] = source.evidence()
        result["wire"] = observe(session.password, source, host.density)
    return result


def keyboard_permission(session):
    case = session.case
    screen = tuple(side * case.host_dpi // 100 for side in HOST_SCREEN)
    host = session.resources.enter_context(
        Desktop(session.directory / "receiver", "host", case.host_dpi, source_size=screen))
    session.host = host
    with graphical_login(host):
        session.start_host()
        original_windows = set(host.windows())
        window = session.start_viewer(case)
        manager = wait_for("The receiver did not open its connection manager",
                           lambda: next(iter(set(host.windows()) - original_windows), None))
        prepare_manager(host, manager)
        return observe_permission(session, window, manager)
