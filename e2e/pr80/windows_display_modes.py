"""Exercise the Windows host's display menu over one authenticated session."""

import struct

from wire import proto


PREFERRED_MODES = ((1280, 720), (1920, 1080), (1024, 768))
MINIMUM_MODE = (800, 600)
VP8_SYNC = b"\x9d\x01\x2a"
VP8_DIMENSION_MASK = 0x3fff


def encoded_size(frame):
    data = frame.data
    if len(data) < 10 or data[3:6] != VP8_SYNC:
        raise ValueError("Invalid VP8 key frame header")
    return tuple(value & VP8_DIMENSION_MASK for value in struct.unpack_from("<HH", data, 6))


def alternate(current, supported):
    usable = {size for size in supported if size != current
              and size[0] >= MINIMUM_MODE[0] and size[1] >= MINIMUM_MODE[1]}
    for size in PREFERRED_MODES:
        if size in usable:
            return size
    if not usable:
        raise RuntimeError(f"The Windows host advertised no alternate usable mode: {sorted(supported)}")
    return min(usable, key=lambda size: (abs(size[0] - current[0]), abs(size[1] - current[1]), size))


def display_info(channel, index, size):
    channel.send(misc=proto.Misc(message_query=proto.MessageQuery(switch_display=index)))
    def matches(message):
        display = message.misc.switch_display
        return (message.misc.HasField("switch_display") and display.display == index
                and (display.width, display.height) == size)
    return channel.until(f"reported Windows display {index} at {size}", matches).misc.switch_display


def request_mode(channel, index, size):
    request = proto.DisplayResolution(display=index, resolution=proto.Resolution(width=size[0], height=size[1]))
    channel.send(misc=proto.Misc(change_display_resolution=request))
    channel.send(misc=proto.Misc(refresh_video_display=index))


def measure(channel, fixture, *, index, size, expected, directory, cursor):
    from windows_xor_session import (MOVE, VIDEO_MARKER_TOLERANCE, click_offset, decode_frame, key_frame,
                                     locate_marker, observed_cursor, send_click)

    def resized_key(message):
        frame = key_frame(message, index)
        return frame is not None and encoded_size(frame) == size

    frame = key_frame(channel.until(f"a Windows key frame at {size}", resized_key), index)
    image = decode_frame(frame, size)
    display = display_info(channel, index, size)
    local = (expected[0] - display.x, expected[1] - display.y)
    marker = locate_marker(image, local)
    if any(abs(a - b) > VIDEO_MARKER_TOLERANCE for a, b in zip(local, marker)):
        raise AssertionError(f"Windows video marker {marker} differs from fixture {local}")
    target = marker[0] + display.x, marker[1] + display.y
    channel.send(mouse_event=proto.MouseEvent(mask=MOVE, x=target[0], y=target[1]))
    channel.send(misc=proto.Misc(request_cursor_data=cursor["id"]))
    shape = observed_cursor(channel)
    if shape != cursor:
        raise AssertionError(f"Windows cursor changed at {size}: {shape}")
    clicks = send_click(channel, fixture, target=target, path=directory / "clicks.txt")
    return {"video_size": encoded_size(frame), "reported_size": [display.width, display.height],
            "video_target": target, "cursor": shape, "input": clicks, "click_offset": click_offset(clicks, target)}


def round_trip(channel, fixture, *, peer, directory, expected, cursor):
    index = peer.current_display
    start = peer.displays[index]
    original = start.width, start.height
    info = display_info(channel, index, original)
    modes = {(res.width, res.height) for res in info.resolutions.resolutions}
    selected = alternate(original, modes)
    print(f"Windows output {index}: {original} -> {selected} -> {original}", flush=True)
    try:
        request_mode(channel, index, selected)
        changed = measure(channel, fixture, index=index, size=selected, directory=directory,
                          expected=expected, cursor=cursor)
    finally:
        request_mode(channel, index, original)
    restored = measure(channel, fixture, index=index, size=original, directory=directory,
                       expected=expected, cursor=cursor)
    return {"original": original, "advertised_modes": sorted(modes), "changed": changed, "restored": restored}
