"""Publish XSETTINGS density after a packaged X11 cursor session starts."""

from contextlib import contextmanager
from dataclasses import replace
import socket
import struct

from assertions import check_cursor, click, resize_default
from desktop import PORT, Desktop, case_user, run, wait_for
from fixture import MARKERS, ROOT, WINDOW
from protocol import matches, observe
from wire import Channel, LOOPBACK, TIMEOUT, login, variant
from x11 import ATOM, INT, OWNER, PTR, X11, XID, bind, connection, window_scaling


SELECTION = b"_XSETTINGS_S0"
SETTINGS = b"_XSETTINGS_SETTINGS"
WINDOW_SCALE = b"Gdk/WindowScalingFactor"
CURRENT_TIME = 0
REPLACE_PROPERTY = 0
BYTE_FORMAT = 8
LITTLE_ENDIAN = 0
INTEGER_SETTING = 0
SETTINGS_SERIAL = 1
UNSCALED_DPI = 100
SETTINGS_WARNING = "Failed to read XSETTINGS cursor density"
SERVER_LOG = "home/.local/share/logs/RustDesk/server/rustdesk_rCURRENT.log"

SET_OWNER = bind(X11, "XSetSelectionOwner", INT, PTR, XID, XID, XID)
CHANGE_PROPERTY = bind(X11, "XChangeProperty", INT, PTR, XID, XID, XID, INT, INT, PTR, INT)
SYNC = bind(X11, "XSync", INT, PTR, INT)


def window_scale_property(density):
    header = struct.pack("<B3xII", LITTLE_ENDIAN, SETTINGS_SERIAL, 1)
    entry = struct.pack("<BxH", INTEGER_SETTING, len(WINDOW_SCALE))
    padding = bytes(-len(WINDOW_SCALE) % 4)
    return header + entry + WINDOW_SCALE + padding + struct.pack("<Ii", SETTINGS_SERIAL, density)


@contextmanager
def unpublished_settings(display):
    with connection(display) as handle:
        selection = ATOM(handle, SELECTION, False)
        settings = ATOM(handle, SETTINGS, False)
        owner = WINDOW(handle, ROOT(handle), 0, 0, 1, 1, 0, 0, 0)
        SET_OWNER(handle, selection, owner, CURRENT_TIME)
        if OWNER(handle, selection) != owner or window_scaling(display) is not None:
            raise AssertionError("The XSETTINGS selection must have an owner without a published property")

        def publish(density):
            data = window_scale_property(density)
            CHANGE_PROPERTY(handle, owner, settings, settings, BYTE_FORMAT, REPLACE_PROPERTY, data, len(data))
            SYNC(handle, False)
            if window_scaling(display) != density:
                raise AssertionError("The X server did not expose the published window scale")

        yield publish


def sample_cursor(channel, source, expected_density):
    data = channel.until("matching source cursor pixels", lambda message: matches(message, source)).cursor_data
    if data.scale != expected_density or data.HasField("high_resolution"):
        raise AssertionError(f"Expected a single X11 cursor image with density {expected_density}, got {data.scale}")
    return {"cursor_id": data.id, **variant(data)}


def check_stage(session, window, source, *, wire, published):
    label = "published" if published else "unpublished"
    case = session.case if published else replace(session.case, host_dpi=UNSCALED_DPI)
    directory = session.evidence / label
    directory.mkdir()
    scene, evidence = check_cursor(session.viewer, case, window, source=source, shape=case.cursor, evidence=directory)
    events = click(session.viewer, session.host, scene, target=MARKERS[1][0])
    return {**evidence, "wire": wire, "input": events}


def settings_read_errors(host):
    log = run("sudo", "-n", "-u", case_user(host.role).pw_name, "cat", host.directory / SERVER_LOG,
              capture_output=True, text=True).stdout
    return log.count(SETTINGS_WARNING)


def late_xsettings(session):
    case = session.case
    host = session.resources.enter_context(
        Desktop(session.directory / "receiver", "host", case.host_dpi, publish_xsettings=False))
    session.host = host
    with unpublished_settings(host.display) as publish:
        session.start_host()
        window = session.start_viewer(case)
        resize_default(session.viewer, window, case)
        source = host.source_cursor(case.cursor)
        with socket.create_connection((LOOPBACK, PORT), timeout=TIMEOUT) as sock:
            channel = Channel(sock)
            peer = login(channel, session.password)
            if peer.displays[peer.current_display].scale != 1.0:
                raise AssertionError("Unpublished cursor density requires a single unscaled X11 display")
            before_wire = sample_cursor(channel, source, 0)
            before = check_stage(session, window, source, wire=before_wire, published=False)

            publish(host.density)
            # The active viewer keeps its shape. A fresh subscriber receives the full snapshot.
            current = observe(session.password, source, 0)
            after_wire = {"cursor_id": current["cursor_id"], **current["outer"]}
            if before_wire["cursor_id"] != after_wire["cursor_id"]:
                raise AssertionError("Publishing window scale changed an unmodified X11 cursor's ID")
            after = check_stage(session, window, source, wire=after_wire, published=True)
        errors = settings_read_errors(host)
        if errors:
            raise AssertionError(f"The host logged {errors} XSETTINGS density read errors during publication")
    return {"unpublished": before, "published": after, "settings": {"read_errors": errors}}
