"""Measure post-offer mouse input in a disposable Windows Flutter session."""
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import time

# Send movement over the session because both apps share the runner's pointer.
MOVE = """
                if std::env::var("DROP_TARGET").as_deref() == Ok("motion") {
                    let send = tx.clone();
                    let motion = move |dy| {
                        let mut msg = base::message_proto::Message::new();
                        msg.set_mouse_event(base::message_proto::MouseEvent {
                            x: x + 100, y: y + dy, ..Default::default()
                        });
                        send.send(Data::Message(msg))
                    };
                    if name.starts_with("immediate") {
                        motion(0)?;
                    } else if name.starts_with("sweep") {
                        motion(0)?;
                        std::thread::spawn(move || {
                            for i in 0..36 {
                                std::thread::sleep(std::time::Duration::from_millis(4));
                                if motion(if i % 2 == 0 { 5 } else { -5 }).is_err() {
                                    log::error!("RD_MOTION failed");
                                    break;
                                }
                            }
                        });
                    } else if name.starts_with("delayed") || name.starts_with("after") {
                        let ms = name.strip_prefix("after").and_then(|s| s.split_once('_'))
                            .map(|(prefix, _)| prefix.parse::<u64>()).transpose()?.unwrap_or(8);
                        std::thread::spawn(move || {
                            std::thread::sleep(std::time::Duration::from_millis(ms));
                            if motion(0).is_err() { log::error!("RD_MOTION failed"); }
                        });
                    }
                }"""

# Persist diagnostics only after the real OLE loop returns.
OUTCOME = r"""
    WCHAR path[MAX_PATH];
    if (GetEnvironmentVariableW(L"RD_MOTION_TRACE", path, MAX_PATH) > 0) {
        FILE *out = NULL;
        if (_wfopen_s(&out, path, L"a") == 0) {
            fprintf(out, "%ld %ld %d %lx\n", point.x, point.y, drag.moved, (unsigned long)result);
            fclose(out);
        }
    }
"""


def insert(path, replacements):
    source = Path(path).read_text(encoding="utf-8")
    for old, new in replacements:
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    Path(path).write_text(source, encoding="utf-8")


def instrument():
    offer = "tx.send(Data::Message(packet(id, Union::Start(start))))?;"
    insert("src/client/io_loop/drop_files.rs", [
        (offer, "let name = start.files[0].name.clone();\n                " + offer + MOVE),
        ("Some(Union::Done(true)) => self.file_drop = None,",
         'Some(Union::Done(true)) => { log::info!("RD_MOTION done"); self.file_drop = None },'),
        ("fn drop_error(&self, error: &str) {",
         'fn drop_error(&self, error: &str) { log::info!("RD_MOTION error {error}");'),
    ])
    changed = "point.x != offer->point.x || point.y != offer->point.y"
    drop = "result = DoDragDrop(object, &drag.source, DROPEFFECT_COPY, &effect);"
    insert("libs/clipboard/src/windows/file_drop.h", [
        ("// Private to wf_cliprdr.c.", "#include <stdio.h>\n// Private to wf_cliprdr.c."),
        ("BOOL feedback;", "BOOL feedback;\n    BOOL moved;"),
        (changed, "(drag->moved = (" + changed + "))"),
        (drop, drop + OUTCOME),
    ])


DELTA = 100
ROUNDS = 10
SAMPLE_SECONDS = 0.8
CANCEL, COPY = 0x40101, 0x40100


def drive(view, point, source):
    import session as s

    assert s.USER.SetCursorPos(10, 10)  # Start sampling clear of the previous trial.
    proc = sp.Popen(["drag.exe", source, *map(str, point), "copy", str(view)])
    points, p = set(), wt.POINT()
    deadline = time.monotonic() + 15
    until = None
    while time.monotonic() < deadline:
        assert s.USER.GetCursorPos(ct.byref(p))
        points.add((p.x, p.y))
        if until is not None and time.monotonic() > until:
            break
        if until is None and proc.poll() is not None:
            until = time.monotonic() + SAMPLE_SECONDS
        time.sleep(0.0005)
    assert proc.wait(timeout=1) == 0
    return points


def explorer(folder):
    import session as s

    return next((w for w in s.windows() if s.text(w) == "CabinetWClass"
                 and folder.name in s.text(w, True)), None)


def place_windows(a, b, origin):
    import session as s

    x, _ = origin
    left, top, width, height = s.bounds(a)
    s.wait_for("second Explorer file pane", lambda: pane(b), 10)
    assert s.USER.SetCursorPos(10, 10)
    topmost = wt.HWND(-1)
    assert s.USER.SetWindowPos(b, topmost, left, top, width, height, 0x40)
    split = x + DELTA // 2
    assert s.USER.SetWindowPos(a, topmost, split - width, top, width, height, 0x40)
    # Activating B must never change the window under A's point.
    ct.windll.gdi32.CreateRectRgn.restype = wt.HANDLE
    region = ct.windll.gdi32.CreateRectRgn(split - left, 0, width, height)
    assert region and s.USER.SetWindowRgn(b, wt.HANDLE(region), True)
    time.sleep(0.3)
    print("Host point", origin, "folder bounds", s.bounds(a), s.bounds(b))


def pane(window):
    import session as s

    children = []
    callback = s.CALLBACK(lambda child, _: children.append(child) or True)
    s.USER.EnumChildWindows(window, callback, 0)
    return any(s.text(w) == "SHELLDLL_DefView" for w in children)


def verify_windows(a, b, origin):
    import session as s

    for offset, window in [(0, a), (DELTA, b)]:
        point = wt.POINT(origin[0] + offset, origin[1])
        hit = s.USER.WindowFromPoint(point)
        parent = s.USER.GetAncestor(hit, 2)
        assert parent == window, (offset, s.text(hit), s.text(parent), parent == a, parent == b)
        while hit and s.text(hit) != "SHELLDLL_DefView":
            hit = s.USER.GetAncestor(hit, 1)
        assert hit, f"Point {offset} is outside the file pane"


def events():
    import session as s

    return re.findall(r"RD_MOTION (done|error File drop cancelled|error|failed)", s.logs())


def error_visible(view):
    import session as s

    # Count Flutter's error-icon color in memory, just as in x11_session.py.
    x, y, width, height = s.bounds(view)
    top, height = y + height // 3, height // 3
    gdi = ct.windll.gdi32
    s.USER.GetDC.restype = gdi.CreateCompatibleDC.restype = gdi.CreateCompatibleBitmap.restype = wt.HANDLE
    screen = wt.HANDLE(s.USER.GetDC(0))
    dc = wt.HANDLE(gdi.CreateCompatibleDC(screen))
    image = wt.HANDLE(gdi.CreateCompatibleBitmap(screen, width, height))
    gdi.SelectObject.restype = wt.HANDLE
    old = wt.HANDLE(gdi.SelectObject(dc, image))
    try:
        assert gdi.BitBlt(dc, 0, 0, width, height, screen, x, top, 0xCC0020)
        buf = ct.create_string_buffer(width * height * 4)
        assert gdi.GetBitmapBits(image, len(buf), buf) == len(buf)
        return buf.raw.count(bytes.fromhex("5f4fe0")) >= 25
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(image)
        gdi.DeleteDC(dc)
        s.USER.ReleaseDC(0, screen)


def dismiss(view):
    import session as s

    s.wait_for("visible cancellation", lambda: error_visible(view), 5)
    x, y, width, height = s.bounds(view)
    assert s.USER.SetCursorPos(x + width // 2, y + height // 2)
    s.USER.mouse_event(2, 0, 0, 0, 0)
    s.USER.mouse_event(4, 0, 0, 0, 0)
    s.wait_for("active viewer", lambda: s.USER.GetForegroundWindow() == view, 3)
    assert s.USER.SetCursorPos(10, 10)  # Leave the loopback viewer before dismissing its modal.
    key = 0x0D
    s.USER.keybd_event(key, 0, 0, 0)
    s.USER.keybd_event(key, 0, 2, 0)
    s.wait_for("dismissed cancellation", lambda: not error_visible(view), 5)
    print("Confirmed and dismissed visible cancellation")


def trial(label, viewer, folders):
    import session as s

    view, point, trace = viewer
    source = s.ROOT / (label + ".bin")
    data = label.encode() * 4096
    source.write_bytes(data)
    count = len(events())
    entries = trace.read_text().splitlines() if trace.exists() else []
    samples = drive(view, point, source)
    result = s.wait_for("viewer result", lambda: events()[count:], 12)
    assert len(result) == 1, result
    records = trace.read_text().splitlines()[len(entries):]
    assert len(records) == 1, "Missing native gesture"
    x, y, moved, status = records[0].split()
    origin = int(x), int(y)
    reached = any(abs(px - origin[0] - DELTA) <= 2 and abs(py - origin[1]) <= 8 for px, py in samples)
    print(label, "B sampled", reached, "pointer mismatch", moved, "OLE", status, "viewer", result[0])
    destination, wrong = (folder / source.name for folder in folders)
    assert not wrong.exists(), "Wrong folder"
    assert source.read_bytes() == data
    if result == ["done"]:
        assert int(status, 16) == COPY
        s.wait_for("matching file in A", lambda: destination.is_file() and destination.read_bytes() == data)
    else:
        assert result == ["error File drop cancelled"] and int(status, 16) == CANCEL
        assert not destination.exists()
        dismiss(view)
    return origin, reached, int(moved), result == ["done"]


def exercise(view):
    import session as s

    point = s.layout(view)
    trace = Path(os.environ["RD_MOTION_TRACE"])
    alt = s.ROOT / "rd-second-explorer"
    folders = s.TARGET, alt
    viewer = view, point, trace
    clipboard = s.USER.GetClipboardSequenceNumber()
    origin, _, _, copied = trial("calibrate", viewer, folders)
    assert copied
    alt.mkdir()
    sp.Popen(["explorer.exe", "/n," + str(alt)])
    a, b = explorer(s.TARGET), s.wait_for("second Explorer", lambda: explorer(alt))
    place_windows(a, b, origin)
    modes = (["still", "delayed", "after16_", "after32_", "after64_", "after128_"]
             if os.environ.get("POINTER_TIMING") == "true" else ["still", "immediate", "sweep", "delayed"])
    results = {name: [] for name in modes}
    for number in range(ROUNDS):
        for mode in modes:
            verify_windows(a, b, origin)
            spot, *outcome = trial(mode + str(number), viewer, folders)
            assert spot == origin, "Window geometry changed"
            results[mode].append(outcome)
    for mode, group in results.items():
        hits, moved, deliveries = (sum(values) for values in zip(*group))
        print("SUMMARY", mode, len(group), "B sampled", hits, "mismatch", moved, "delivered", deliveries)
        if mode == "still":
            assert deliveries == ROUNDS and not moved and not hits
        if mode == "sweep" or mode.startswith("after"):
            assert hits, "Movement never reached the host"
    assert clipboard == s.USER.GetClipboardSequenceNumber() and not list(alt.iterdir())
    assert s.logs().count("handle_peer_info :") == 1


def run():
    import session as s

    s.TARGET.mkdir(parents=True)
    password = secrets.token_hex(12)
    s.configure(password)
    os.environ["RD_MOTION_TRACE"] = str(s.ROOT / "gesture.log")
    server = s.start(s.APP, "--server")
    time.sleep(4)
    client = s.start(s.APP, "--connect", "127.0.0.1:21118", "--password", password)
    try:
        s.wait_for("authenticated video", lambda: "Received first video frame" in s.logs(), 50)
        assert "has_file_drop" in s.logs()
        exercise(s.wait_for("remote viewer", s.remote))
    finally:
        for proc in (server, client):
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--instrument"]:
        instrument()
    else:
        assert os.environ["DROP_TARGET"] == "motion"
        run()
