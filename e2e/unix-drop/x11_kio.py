"""Exercise native file manager overwrite dialogs on isolated X11 desktops."""
import os
from pathlib import Path
import subprocess as sp
import sys
import time


def prepare():
    example = Path("e2e/unix-drop/transfer.rs").read_text()
    # Let the real five-minute receiver timeout win over the example's own deadline.
    assert example.count("const TIMEOUT_MS: u64 = 45_000;") == 1
    example = example.replace("const TIMEOUT_MS: u64 = 45_000;", "const TIMEOUT_MS: u64 = 330_000;")
    # The Python harness checks destination bytes after the rename job completes.
    check = "Ok(reads) => check_files(&target, &mode, reads),"
    assert example.count(check) == 1
    example = example.replace(check, '''Ok(reads) => {
            ensure!(!clipboard::platform::file_drop::drop_in_progress(), "Desktop still busy");
            eprintln!("Done after {reads} reads, ready for another drop");
            Ok(())
        },''')
    start = example.index("let names: &[&str] = match mode.as_str() {")
    end = example.index("let (left, right) = tokio::io::duplex(PIPE_SIZE);", start)
    example = (example[:start] + 'let leaf = env::var("PROBE_LEAF")?;\n'
               '        let names = &[leaf.as_str()];\n        ' + example[end:])
    dest = Path("libs/clipboard/examples/preview_drop.rs")
    dest.parent.mkdir(exist_ok=True)
    assert not dest.exists()
    dest.write_text(example)


def widgets(item, depth=0, extra=()):
    from gi.repository import Atspi

    if depth > 12:
        return
    if item.get_role() in (Atspi.Role.MENU_ITEM, Atspi.Role.PUSH_BUTTON, Atspi.Role.TOGGLE_BUTTON) + extra:
        if item.get_state_set().contains(Atspi.StateType.SHOWING):
            yield item
    for index in range(item.get_child_count()):
        child = item.get_child_at_index(index)
        if child:
            yield from widgets(child, depth + 1, extra)


def visible_errors():
    from gi.repository import Atspi

    roles = (Atspi.Role.LABEL, Atspi.Role.ALERT, Atspi.Role.DIALOG, Atspi.Role.STATUS_BAR)
    terms = ("error", "failed", "not found", "does not exist", "no such file", "could not",
             "cannot", "unable", "copying", "skip", "retry", "cancel", "probe.txt", "replace")
    markers = set()
    for obj in widgets(Atspi.get_desktop(0), extra=roles):
        label = (obj.get_name() or "").replace("&", "").lower()
        for term in terms:
            if term in label:
                markers.add((obj.get_role_name(), term))
    print("Visible controls after failed Replace", sorted(markers), flush=True)


def wait_for_prompt(manager):
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    opened = False
    labels = set()
    desktop = Atspi.get_desktop(0)
    until = time.monotonic() + 13
    while time.monotonic() < until:
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if not app:
                continue
            for obj in widgets(app):
                label = (obj.get_name() or "").replace("&", "").strip()
                labels.add(label)
                if label in ("Overwrite", "Replace") and obj.get_n_actions():
                    return obj
                if manager == "dolphin" and label == "Copy Here" and not opened:
                    print("Clicked Copy Here", flush=True)
                    assert obj.do_action(0)
                    opened = True
                    break
        time.sleep(0.1)
    print("Available controls", sorted(labels)[:40])
    windows = sp.check_output(["xwininfo", "-root", "-tree"], text=True).splitlines()
    print("Dolphin windows", [line.strip() for line in windows if 'dolphin' in line.lower()][:10])
    raise AssertionError("No overwrite prompt")


def run(manager, kind):
    from x11 import command, show
    from x11_preview import samples
    from x11_session import mounts

    assert not mounts()
    base = Path.home()
    target = base / "destination"
    source = target.with_suffix(".source")
    target.mkdir()
    source.mkdir()
    ext = kind.removeprefix("new")
    old, new = samples(ext, base)
    if ext.isdecimal():
        size = int(ext)
        pattern = bytes(range(251))
        new = (pattern * (size // len(pattern) + 1))[:size]
        ext = "plain"
    if ext == "empty":
        new = b""
    if ext == "large":
        new = bytes(range(251)) * 8193
    name = "probe" + {"plain": "", "png": ".png", "txt": ".txt", "empty": ".txt", "large": ""}[ext]
    win, x, y = show(target, manager)
    if not kind.startswith("new"):
        (target / name).write_bytes(old)
    (source / name).write_bytes(new)
    time.sleep(1)
    command("xdotool", "mousemove", str(x), str(y))
    if manager == "dolphin":
        command("xdotool", "keydown", "ctrl")
    args = ["target/debug/examples/preview_drop", str(x), str(y), str(target), "probe"]
    with sp.Popen(args, env=dict(os.environ, PROBE_LEAF=name)) as proc:
        try:
            if manager == "dolphin":
                time.sleep(1)
                command("xdotool", "keyup", "ctrl")
            copied = confirm(proc, manager, target / name, (old, new, kind))
        finally:
            if proc.poll() is None:
                proc.terminate()
    assert (source / name).read_bytes() == new
    assert not mounts()
    assert copied, "The drop ended early or did not copy the expected bytes"


def confirm(proc, manager, dest, fixture):
    from x11_session import mounts

    old, new, kind = fixture
    active = True
    if not kind.startswith("new"):
        prompt = wait_for_prompt(manager)
        time.sleep(5)
        active = proc.poll() is None and len(mounts()) == 1
        print("At confirmation", manager, kind, "active", active, "bytes", len(new), flush=True)
        assert dest.read_bytes() == old
        assert prompt.do_action(0)
    before = time.monotonic()
    while time.monotonic() - before < 4:
        if dest.is_file() and dest.read_bytes() == new:
            break
        time.sleep(0.1)
    match = dest.is_file() and dest.read_bytes() == new
    try:
        code = proc.wait(timeout=4)
    except sp.TimeoutExpired:
        print("Waiting for completion", manager, kind, "bytes", len(new), "matched", match,
              "mounts", len(mounts()), flush=True)
        code = proc.wait(timeout=340)
    print("Final", manager, kind, "matched", match, "return", code,
          "mounts", len(mounts()), "seconds", round(time.monotonic() - before, 2),
          "original intact", dest.is_file() and dest.read_bytes() == old)
    if not kind.startswith("new") and not match:
        visible_errors()
    return active and code == 0 and match


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    else:
        run(*sys.argv[1:])
