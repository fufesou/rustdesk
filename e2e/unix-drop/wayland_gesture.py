"""Drive a real GTK drag and move the controller pointer only after releasing it."""

import re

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


def exercise(point, dest, folder_center):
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
