"""Check a packaged Windows host over authenticated loopback remote desktop."""

from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import time

from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image

from wire import Channel, LOOPBACK, TIMEOUT, login, pixels, proto, variant


PORT = 21118
POLL_INTERVAL = 0.1
PROCESS_EXIT_TIMEOUT = 5
CURSOR_SIZE = (34, 34)
CURSOR_HOTSPOT = (18, 10)
CURSOR_MARKS = ((2, 3), CURSOR_HOTSPOT, (29, 22))
TRANSPARENT, BLACK, WHITE = (0, 0, 0, 0), (0, 0, 0, 255), (255, 255, 255, 255)
MARKER_COLOR = (29, 216, 229)
MARKER_SEARCH_RADIUS = 32
MARKER_COLOR_TOLERANCE = 24
VIDEO_MARKER_TOLERANCE = 2
WINDOWS_POINTER_TOLERANCE = 1
IVF_HEADER_SIZE = 32
LEFT_BUTTON = 1 << 3
MOVE, PRESS, RELEASE = (0, LEFT_BUTTON | 1, LEFT_BUTTON | 2)


def configure(password):
    folder = Path(os.environ["APPDATA"]) / "RustDesk" / "config"
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "RustDesk.toml").write_text(f"password = '{password}'\n", encoding="ascii")
    options = (
        "[options]\ncustom-rendezvous-server = '127.0.0.1'\n"
        "enable-lan-discovery = 'N'\nenable-check-update = 'N'\n"
        "direct-server = 'Y'\nwhitelist = '127.0.0.1/32,::1/128'\n"
        "approve-mode = 'password'\nverification-method = 'use-permanent-password'\n"
    )
    (folder / "RustDesk2.toml").write_text(options, encoding="ascii")


@contextmanager
def launch(executable, *arguments):
    with subprocess.Popen([executable, *arguments], cwd=executable.parent,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=PROCESS_EXIT_TIMEOUT)


def wait_for(process, description, probe):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{description}: {Path(process.args[0]).name} exited with {process.returncode}")
        value = probe()
        if value is not None:
            return value
        time.sleep(POLL_INTERVAL)
    raise TimeoutError(description)


def connect():
    try:
        return socket.create_connection((LOOPBACK, PORT), timeout=TIMEOUT)
    except ConnectionRefusedError:
        return None


def read_target(path):
    return tuple(map(int, path.read_text().split(","))) if path.is_file() else None


def key_frame(message, display_index):
    if message.HasField("video_frame") and message.video_frame.display == display_index:
        codec = message.video_frame.WhichOneof("union")
        if codec != "vp8s":
            raise AssertionError(f"The Windows host selected {codec}, expected VP8")
        return next((frame for frame in message.video_frame.vp8s.frames if frame.key), None)
    return None


def decode_frame(frame, size):
    header = struct.pack("<4sHH4sHHIIII", b"DKIF", 0, IVF_HEADER_SIZE, b"VP80", *size, 1, 1, 1, 0)
    ivf = header + struct.pack("<IQ", len(frame.data), 0) + frame.data
    output = subprocess.run([get_ffmpeg_exe(), "-v", "error", "-f", "ivf", "-i", "pipe:0",
                             "-pix_fmt", "rgb24", "-frames:v", "1", "-f", "rawvideo", "pipe:1"],
                            input=ivf, stdout=subprocess.PIPE, check=True, timeout=TIMEOUT).stdout
    return Image.frombytes("RGB", size, output)


def frame_target(channel, peer, fixture_target):
    index = peer.current_display
    display = peer.displays[index]
    message = channel.until("a VP8 key frame for the active Windows display", lambda value: key_frame(value, index))
    image = decode_frame(key_frame(message, index), (display.width, display.height))
    expected = (fixture_target[0] - display.x, fixture_target[1] - display.y)
    measured = locate_marker(image, expected)
    if any(abs(actual - wanted) > VIDEO_MARKER_TOLERANCE for actual, wanted in zip(measured, expected)):
        raise AssertionError(f"Video marker {measured} differs from the Win32 fixture position {expected}")
    return (measured[0] + display.x, measured[1] + display.y), display


def locate_marker(image, expected):
    x, y = expected
    radius = MARKER_SEARCH_RADIUS
    matching = []
    for row in range(max(0, y - radius), min(image.height, y + radius + 1)):
        for column in range(max(0, x - radius), min(image.width, x + radius + 1)):
            rgb = image.getpixel((column, row))
            if all(abs(actual - color) <= MARKER_COLOR_TOLERANCE for actual, color in zip(rgb, MARKER_COLOR)):
                matching.append((column, row))
    if not matching:
        raise AssertionError(f"The captured Windows video does not contain the fixture marker near {expected}")
    return tuple(round((min(axis) + max(axis)) / 2) for axis in zip(*matching))


def outlined_rgba():
    image = Image.new("RGBA", CURSOR_SIZE, TRANSPARENT)
    for x, y in CURSOR_MARKS:
        for row in range(y - 1, y + 2):
            for column in range(x - 1, x + 2):
                image.putpixel((column, row), BLACK if (column, row) == (x, y) else WHITE)
    return image.tobytes()


def save_capture(cursor, name):
    output = Path(os.environ["RUNNER_TEMP"]) / "pr80-wire"
    output.mkdir(exist_ok=True)
    Image.frombytes("RGBA", (cursor.width, cursor.height), pixels(cursor)).save(output / f"{name}.png")


def observed_cursor(channel):
    response = channel.until("the outlined 34×34 Win32 cursor", lambda message: message.HasField("cursor_data")
                             and (message.cursor_data.width, message.cursor_data.height) == CURSOR_SIZE)
    cursor = response.cursor_data
    if (cursor.hotx, cursor.hoty) != CURSOR_HOTSPOT or pixels(cursor) != outlined_rgba():
        raise AssertionError("The remote XOR cursor's image or hotspot disagrees with the Win32 fixture")
    save_capture(cursor, "xor")
    return {"id": cursor.id, **variant(cursor)}


def recorded_clicks(path):
    if not path.is_file():
        return []
    clicks = []
    for row in path.read_text().splitlines(keepends=True):
        if row.endswith("\n"):
            name, x, y = row.strip().split(",")
            clicks.append({"event": name, "x": int(x), "y": int(y)})
    return clicks


def click_offset(clicks, target):
    if [event["event"] for event in clicks] != ["press", "release"]:
        raise AssertionError(f"Expected one Windows press and release: {clicks}")
    landed = {(event["x"], event["y"]) for event in clicks}
    if len(landed) != 1:
        raise AssertionError(f"The Windows pointer moved during the click: {clicks}")
    point, = landed
    offset = tuple(actual - expected for actual, expected in zip(point, target))
    # Windows SendInput rounds normalized absolute pointer coordinates to screen pixels.
    if any(abs(delta) > WINDOWS_POINTER_TOLERANCE for delta in offset):
        raise AssertionError(f"The Windows click missed the video target {target}: {point}")
    return offset


def pointer_state(fixture, target):
    user = ctypes.WinDLL("user32", use_last_error=True)
    point = wintypes.POINT()
    if not user.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    user.WindowFromPoint.argtypes = (wintypes.POINT,)
    user.WindowFromPoint.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    process_id = wintypes.DWORD()
    handle = user.WindowFromPoint(wintypes.POINT(*target))
    user.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
    return {"pointer": [point.x, point.y], "fixture_at_target": process_id.value == fixture.pid}


def send_click(channel, fixture, *, target, path):
    before = len(recorded_clicks(path))
    channel.send(mouse_event=proto.MouseEvent(mask=PRESS, x=target[0], y=target[1]))
    try:
        wait_for(fixture, "The Win32 fixture did not receive the remote press", lambda: recorded_clicks(path)[before:] or None)
    except TimeoutError as error:
        raise AssertionError(f"{error}; {pointer_state(fixture, target)}; input: {recorded_clicks(path)}") from error
    finally:
        channel.send(mouse_event=proto.MouseEvent(mask=RELEASE, x=target[0], y=target[1]))
    try:
        return wait_for(fixture, "The Win32 fixture did not receive the remote release",
                        lambda: (clicks if len(clicks := recorded_clicks(path)[before:]) >= 2 else None))
    except TimeoutError as error:
        raise AssertionError(f"{error}; {pointer_state(fixture, target)}; input: {recorded_clicks(path)}") from error


def system_cursor(channel, name):
    message = channel.until(f"system cursor {name}", lambda m: m.HasField("cursor_data") or m.HasField("cursor_id"))
    if message.HasField("cursor_id"):
        cursor_id = message.cursor_id
        channel.send(misc=proto.Misc(request_cursor_data=cursor_id))
        message = channel.until(f"cached {name}", lambda m: m.HasField("cursor_data") and m.cursor_data.id == cursor_id)
    cursor = message.cursor_data
    if not any(pixels(cursor)[3::4]):
        raise AssertionError(f"Invisible Windows {name} cursor")
    save_capture(cursor, name)
    return variant(cursor)


def check_system_cursors(channel, fixture, *, target, directory):
    shapes = []
    for index, name in enumerate(("arrow", "text", "hand", "resize", "arrow")):
        shape = system_cursor(channel, name)
        line = (directory / "system.txt").read_text().splitlines()[index]
        width, height, x, y = map(int, line.split(","))
        # Monochrome inversion adds a one-pixel outline on all sides.
        border = shape["hotspot"][0] - x
        if (border not in (0, 1) or shape["hotspot"][1] != y + border or shape["density"] != 1
                or shape["size"] != [width + 2 * border, height + 2 * border]):
            raise AssertionError(f"{name} differs from the 100% Win32 cursor {line}: {shape}")
        clicks = send_click(channel, fixture, target=target, path=directory / "clicks.txt")
        shapes.append({"name": name, "cursor": shape, "click_offset": click_offset(clicks, target)})
        print(f"{name} {shape['size']} hotspot {shape['hotspot']} click {shapes[-1]['click_offset']}", flush=True)
    if shapes[0]["cursor"] != shapes[-1]["cursor"] or len({s["cursor"]["pixels_sha256"] for s in shapes}) != 4:
        raise AssertionError("Expected four different Windows cursor images and a matching final arrow")
    return shapes


def observe_session(channel, fixture, *, password, directory):
    peer = login(channel, password, codec=proto.SupportedDecoding.VP8)
    print("Authenticated on the Windows direct session", flush=True)
    expected = read_target(directory / "target.txt")
    target, display = frame_target(channel, peer, expected)
    print(f"Found the video marker at {target}", flush=True)
    channel.send(mouse_event=proto.MouseEvent(mask=MOVE, x=target[0], y=target[1]))
    cursor = observed_cursor(channel)
    print(f"Verified the cursor bitmap and hotspot {cursor['hotspot']}", flush=True)
    clicks = send_click(channel, fixture, target=target, path=directory / "clicks.txt")
    offset = click_offset(clicks, target)
    print(f"Win32 received the press and release with a pixel offset of {offset}", flush=True)
    result = {"endpoint_type": "windows-to-loopback-protocol", "display": [display.width, display.height],
              "video_target": target, "win32_target": expected, "cursor": cursor, "input": clicks,
              "click_offset": offset}
    if os.environ.get("PR80_WINDOWS_SCENARIO") == "display-modes":
        from windows_display_modes import round_trip
        result["display_modes"] = round_trip(channel, fixture, peer=peer, directory=directory,
                                             expected=expected, cursor=cursor)
    if os.environ.get("PR80_WINDOWS_SCENARIO") == "system":
        result["system"] = check_system_cursors(channel, fixture, target=target, directory=directory)
    channel.send(misc=proto.Misc(close_reason="Windows cursor checks complete"))
    return result


def run(bundle, fixture_path, report):
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("The session must run on an ephemeral Windows GitHub runner")
    password = secrets.token_hex(16)
    configure(password)
    binary = bundle / "rustdesk.exe"
    with ExitStack() as resources:
        directory = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        fixture = resources.enter_context(launch(fixture_path, directory))
        wait_for(fixture, "The Win32 cursor fixture did not open", lambda: read_target(directory / "target.txt"))
        host = resources.enter_context(launch(binary, "--server"))
        connection = resources.enter_context(wait_for(host, "RustDesk did not start its direct server", connect))
        result = observe_session(Channel(connection), fixture, password=password, directory=directory)
    result.update(source=os.environ["PR80_SOURCE"], test_commit=os.environ["GITHUB_SHA"],
                  runner_image=os.environ["ImageOS"], runner_image_version=os.environ["ImageVersion"],
                  host_sha256=sha256(binary.read_bytes()).hexdigest())
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run(*(Path(argument).resolve() for argument in sys.argv[1:]))
