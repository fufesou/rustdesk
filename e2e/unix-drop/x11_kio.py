"""Exercise native file manager overwrite dialogs on isolated X11 desktops."""
import os
from pathlib import Path
import subprocess as sp
import sys
import time


def try_empty_reads():
    host = Path("libs/clipboard/src/platform/unix/file_drop.rs")
    text = host.read_text()
    opening = """    fn open(&mut self, _: &Request<'_>, ino: u64, _: i32, reply: fuser::ReplyOpen) {
        let empty = self.node(ino).is_some_and(|n| n.size == Some(0));
        let mode = if empty { fuser::consts::FOPEN_DIRECT_IO } else { 0 };
        reply.opened(0, mode);
    }

"""
    marker = "    fn read(\n"
    complete = "        if flags & libc::O_NOATIME == 0 && offset + u64::from(length) == total {\n            self.eof.insert(ino);\n        }\n"
    close = " || self.node(ino).is_some_and(|n| n.size == Some(0))"
    assert all(text.count(s) == 1 for s in (marker, complete, close))
    text = text.replace(marker, opening + marker).replace(close, "").replace(complete, "")
    host.write_text(text.replace("        if length == 0 {", complete + "        if length == 0 {"))


def prepare():
    from x11_preview import instrument

    instrument()
    try_empty_reads()
    example = Path("e2e/unix-drop/transfer.rs").read_text()
    # The Python harness checks destination bytes after the rename job completes.
    check = "Ok(reads) => check_files(&target, &mode, reads),"
    assert example.count(check) == 1
    example = example.replace(check, 'Ok(reads) => { eprintln!("Done after {reads} reads"); Ok(()) },')
    start = example.index("let names: &[&str] = match mode.as_str() {")
    end = example.index("let (left, right) = tokio::io::duplex(PIPE_SIZE);", start)
    example = (example[:start] + 'let leaf = env::var("PROBE_LEAF")?;\n'
               '        let names = &[leaf.as_str()];\n        ' + example[end:])
    dest = Path("libs/clipboard/examples/preview_drop.rs")
    dest.parent.mkdir(exist_ok=True)
    assert not dest.exists()
    dest.write_text(example)


def widgets(item, depth=0):
    from gi.repository import Atspi

    if depth > 12:
        return
    if item.get_role() in (Atspi.Role.MENU_ITEM, Atspi.Role.PUSH_BUTTON, Atspi.Role.TOGGLE_BUTTON):
        if item.get_state_set().contains(Atspi.StateType.SHOWING):
            yield item
    for index in range(item.get_child_count()):
        child = item.get_child_at_index(index)
        if child:
            yield from widgets(child, depth + 1)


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

    base = Path.home()
    target = base / "destination"
    source = target.with_suffix(".source")
    target.mkdir()
    source.mkdir()
    old, new = samples(kind, base)
    if kind in ("empty", "newempty"):
        new = b""
    name = "probe" + {"plain": "", "png": ".png", "txt": ".txt", "empty": ".txt", "newempty": ".txt"}[kind]
    win, x, y = show(target, manager)
    if kind != "newempty":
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
            confirm(proc, manager, target / name, (old, new, kind))
        finally:
            if proc.poll() is None:
                proc.terminate()
    assert (source / name).read_bytes() == new


def confirm(proc, manager, dest, fixture):
    old, new, kind = fixture
    if kind == "newempty":
        assert proc.wait(timeout=15) == 0 and dest.read_bytes() == new
        print("Final", manager, kind, "matched", True)
        return
    prompt = wait_for_prompt(manager)
    time.sleep(5)
    active = proc.poll() is None
    print("At confirmation", manager, kind, "active", active, "bytes", len(new), flush=True)
    assert dest.read_bytes() == old
    assert prompt.do_action(0)
    code = proc.wait(timeout=16)
    before = time.monotonic()
    while time.monotonic() - before < 4:
        if dest.is_file() and dest.read_bytes() == new:
            break
        time.sleep(0.1)
    match = dest.is_file() and dest.read_bytes() == new
    print("Final", manager, kind, "matched", match, "return", code)
    assert active and code == 0 and match


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    else:
        run(*sys.argv[1:])
