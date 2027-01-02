"""Exercise post-release pointer motion and Replace with real GTK drags."""

import os
import re
import time

import x11_session as viewer
from wayland import ROOT

STEPS = 18
TRIALS_PER_DIRECTION = 5


def coordinates(events):
    moves = re.findall(rb"wl_data_device[@#]\d+\.motion\(\d+, ([\d.]+), ([\d.]+)\)", events)
    return [tuple(round(float(c)) for c in point) for point in moves]


def drop(start, end, index):
    dest = ROOT / "destination"
    source = ROOT / f"z-gesture-{index}.txt"
    data = source.name.encode()
    source.write_bytes(data)
    moves = []
    if start != end:
        moves = [tuple(round(a + (b - a) * i / STEPS) for a, b in zip(start, end))
                 for i in range(1, STEPS + 1)]
    trace = ROOT / "files"
    before = trace.stat().st_size
    window = viewer.drag([source], start, moves)
    window.destroy()

    def delivered():
        paths = list(dest.rglob(source.name))
        return paths if paths and not viewer.mounts() else None

    try:
        files = viewer.wait_for("Nautilus delivery after Flutter drag", delivered, 12)
    finally:
        events = trace.read_bytes()[before:]
        coords = coordinates(events)
        print("Flutter gesture", index, "release", start, "move to", end,
              "Nautilus drag motion", coords[-6:], "drops", events.count(b".drop()"))
    assert len(files) == 1 and files[0].read_bytes() == data and source.read_bytes() == data
    print("Flutter gesture delivered", str(files[0].relative_to(dest)))
    return files[0].parent, coords


def locate(point, dest, folder_center):
    # Measure the live canvas scale and offset with two stationary background drops.
    second = point[0] + 120, point[1]
    first_dir, left = drop(point, point, 0)
    next_dir, right = drop(second, second, 1)
    assert first_dir == next_dir == dest and left and right
    assert right[-1][0] > left[-1][0]
    scale = (second[0] - point[0]) / (right[-1][0] - left[-1][0])
    center = viewer.wait_for("Nautilus folder", folder_center, 8)
    icon = tuple(round(a + (b - c) * scale) for a, b, c in zip(point, center, left[-1]))
    blank = icon[0], icon[1] + 100
    print("Flutter calibrated folder", center, "viewer", icon, "background", blank)
    assert drop(icon, icon, 2)[0] == dest / "Alternate"
    assert drop(blank, blank, 3)[0] == dest
    return icon, blank


def preview(point, dest):
    from x11_preview import samples
    from x11_review import prompt_button

    for kind, suffix, delay in (("plain", "", 5), ("png", ".png", 33)):
        source = ROOT / ("rd-preview" + suffix)
        target = dest / source.name
        old, new = samples(kind, ROOT)
        target.write_bytes(old)
        source.write_bytes(new)
        log_start = len(viewer.logs())
        trace = ROOT / "files"
        start = trace.stat().st_size
        window = viewer.drag([source], point)
        window.destroy()
        viewer.wait_for("Wayland Replace prompt", prompt_button, 15)
        time.sleep(delay)
        before = viewer.logs()[log_start:]
        assert b".drop()" in trace.read_bytes()[start:]
        print("Wayland before Replace", kind, delay, "seconds, reads", before.count("RD_VIEW Read"),
              "mounts", len(viewer.mounts()), "Done", before.count("RD_VIEW Done"))
        assert target.read_bytes() == old and len(viewer.mounts()) == 1
        assert "RD_VIEW Done" not in before and "RD_VIEW Read" in before
        button = prompt_button()
        assert button and button.do_action(0)
        viewer.wait_for("Wayland copy", lambda: target.is_file() and target.read_bytes() == new
                        and not viewer.mounts() and "RD_VIEW Done" in viewer.logs()[log_start:], 15)
        after = viewer.logs()[log_start:]
        assert after.count("RD_VIEW Done") == 1 and "RD_VIEW Error" not in after
        assert source.read_bytes() == new
        print("Verified Wayland Replace", kind, len(new), "bytes, reads", after.count("RD_VIEW Read"))
    assert viewer.logs().count("handle_peer_info :") == 1


def exercise(point, dest, folder_center):
    if os.environ["SCENARIO"] == "preview":
        return preview(point, dest)
    alternate = dest / "Alternate"
    alternate.mkdir()
    icon, blank = locate(point, dest, folder_center)
    wrong = 0
    index = 4
    for _ in range(TRIALS_PER_DIRECTION):
        for start, end, expected in ((icon, blank, alternate), (blank, icon, dest)):
            actual, _ = drop(start, end, index)
            wrong += int(actual != expected)
            index += 1
    assert viewer.logs().count("handle_peer_info :") == 1
    print("Flutter after release, wrong folders", wrong, "of", TRIALS_PER_DIRECTION * 2)
    assert wrong == 0, "Flutter drop followed post-release pointer motion"
