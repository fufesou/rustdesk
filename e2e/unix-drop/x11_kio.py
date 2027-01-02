"""Exercise native file manager overwrite dialogs on isolated X11 desktops."""
import os
from pathlib import Path
import subprocess as sp
import sys
import time


def prepare():
    example = Path("e2e/unix-drop/transfer.rs").read_text()
    # The Python harness checks destination bytes after the rename job completes.
    check = "Ok(reads) => check_files(&target, &mode, reads),"
    assert example.count(check) == 1
    example = example.replace(check, 'Ok(reads) => { eprintln!("Done after {reads} reads"); Ok(()) },')
    if os.environ.get("EMPTY_REPLACE") == "true":
        init = """
        use hbb_common::{env_logger, log};
        use std::io::Write;
        env_logger::Builder::new().filter_module("fuser::request", log::LevelFilter::Debug)
            .format(|buf, record| {
                let line = record.args().to_string();
                if let Some((_, args)) = line.split_once(") ino ") {
                    if let Some(op) = args.split_whitespace().nth(1) {
                        writeln!(buf, "FUSE request {op}")?;
                    }
                }
                Ok(())
            }).try_init()?;
        """
        anchor = 'let target = PathBuf::from(args.next().context("root")?);'
        assert example.count(anchor) == 1
        example = example.replace(anchor, init + anchor)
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

    base = Path.home()
    target = base / "destination"
    source = target.with_suffix(".source")
    target.mkdir()
    source.mkdir()
    ext = kind.removeprefix("new")
    old, new = samples(ext, base)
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
            confirm(proc, manager, target / name, (old, new, kind))
        finally:
            if proc.poll() is None:
                proc.terminate()
    assert (source / name).read_bytes() == new


def confirm(proc, manager, dest, fixture):
    old, new, kind = fixture
    active = True
    if not kind.startswith("new"):
        prompt = wait_for_prompt(manager)
        time.sleep(5)
        active = proc.poll() is None
        print("At confirmation", manager, kind, "active", active, "bytes", len(new), flush=True)
        assert dest.read_bytes() == old
        assert prompt.do_action(0)
    before = time.monotonic()
    while time.monotonic() - before < 4:
        if dest.is_file() and dest.read_bytes() == new:
            break
        time.sleep(0.1)
    match = dest.is_file() and dest.read_bytes() == new
    code = proc.wait(timeout=16)
    print("Final", manager, kind, "matched", match, "return", code,
          "original intact", dest.is_file() and dest.read_bytes() == old)
    if kind == "empty" and not match:
        visible_errors()
    assert active and code == 0 and match


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    else:
        run(*sys.argv[1:])
