"""Exercise Nautilus metadata reads before a confirmed Replace on a real X11 drop."""
import os
from pathlib import Path
import re
import sys
import time


def instrument():
    host = Path("libs/clipboard/src/platform/unix/file_drop.rs")
    source = host.read_text()
    for operation in ("read", "release"):
        start = source.index(f"    fn {operation}(\n")
        end = source.index(") {", start) + len(") {")
        signature = source[start:end].replace("_: i32,", "flags: i32,")
        assert "flags: i32," in signature
        trace = f'\n        eprintln!("RD_FUSE {operation} noatime={{}}", flags & libc::O_NOATIME != 0);'
        source = source[:start] + signature + trace + source[end:]
    host.write_text(source)
    viewer = Path("src/client/io_loop/drop_files.rs")
    source = viewer.read_text()
    for event in ("Read(request)", "Done(true)", "Error(error)"):
        arm = f"Some(Union::{event}) => "
        assert source.count(arm) == 1
        label = event.split("(")[0]
        marker = f'eprintln!("RD_VIEW {label}");'
        if label == "Done":
            old = arm + "self.file_drop = None,"
            assert old in source
            source = source.replace(old, arm + "{ " + marker + " self.file_drop = None },")
        else:
            assert arm + "{" in source
            source = source.replace(arm + "{", arm + "{ " + marker)
    viewer.write_text(source)


def samples(kind, home):
    from gi.repository import GdkPixbuf
    from x11_review import NEW, OLD

    if kind != "png":
        return OLD, NEW

    def png(name, color):
        path = home / name
        pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 64)
        pix.fill(color)
        assert pix.savev(str(path), "png", [], [])
        return path.read_bytes()

    return png("old.png", 0x123456FF), png("new.png", 0xFA5142FF)


def report(label, viewer, target):
    from x11_session import logs, mounts, rejection_visible

    content = logs()
    events = re.findall(r"RD_(?:FUSE (?:read|release) noatime=(?:true|false)|VIEW (?:Read|Done|Error))", content)
    print(label, "mounts", len(mounts()), "target present", target.is_file(),
          "viewer error", rejection_visible(viewer), "events", events, flush=True)
    return events


def check():
    from x11_review import prompt_button
    from x11_session import DEST, HOME, controller_drag, login, logs, mounts, rejection_visible, wait_for

    _, kind, seconds = os.environ["SCENARIO"].split("-")
    suffix = {"plain": "", "txt": ".txt", "png": ".png"}[kind]
    viewer = login()
    old, new = samples(kind, HOME)
    source = HOME / ("rd-sample-7318" + suffix)
    target = DEST / source.name
    source.write_bytes(new)
    target.write_bytes(old)
    controller_drag([source], viewer)
    wait_for("Replace prompt", prompt_button, 15)
    report("Prompt opened", viewer, target)
    time.sleep(int(seconds))
    before = report("Before confirmation", viewer, target)
    mounted = len(mounts()) == 1
    assert target.read_bytes() == old
    button = prompt_button()
    assert button and button.do_action(0)
    print("Clicked Replace", kind, len(new), "bytes after", seconds, "seconds", flush=True)

    def copied():
        return target.is_file() and target.read_bytes() == new

    def finished():
        return (copied() and not mounts() and "RD_VIEW Done" in logs()) or rejection_visible(viewer) or (
            not mounts() and not copied() and not prompt_button() and prompt_button("Cancel"))

    try:
        wait_for("copy or file manager error", finished, 15)
    finally:
        after = report("After confirmation", viewer, target)
        print("Replace result", kind, seconds, "copied", copied(), "old target preserved",
              target.is_file() and target.read_bytes() == old, "source intact", source.read_bytes() == new)
    assert mounted and "RD_VIEW Done" not in before, "Completed before confirmation"
    assert source.read_bytes() == new and copied() and not mounts()
    assert not rejection_visible(viewer) and "RD_VIEW Error" not in after
    assert "RD_VIEW Read" in after and after.count("RD_VIEW Done") == 1


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--instrument"]:
        instrument()
    else:
        check()
