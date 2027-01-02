"""Exercise native file manager overwrite dialogs on isolated X11 desktops."""
import os
from pathlib import Path
import subprocess as sp
import sys
import time


def prepare():
    from x11_preview import instrument

    instrument()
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
    if kind == "empty":
        new = b""
    name = "probe" + {"plain": "", "png": ".png", "txt": ".txt", "empty": ".txt"}[kind]
    win, x, y = show(target, manager)
    (target / name).write_bytes(old)
    (source / name).write_bytes(new)
    time.sleep(1)
    command("xdotool", "mousemove", str(x), str(y))
    args = ["target/debug/examples/preview_drop", str(x), str(y), str(target), "probe"]
    proc = sp.Popen(args, env=dict(os.environ, PROBE_LEAF=name))
    prompt = wait_for_prompt(manager)
    time.sleep(5)
    active = proc.poll() is None
    print("At confirmation", manager, kind, "active", active, "bytes", len(new), flush=True)
    assert (target / name).read_bytes() == old
    assert prompt.do_action(0)
    code = proc.wait(timeout=16)
    before = time.monotonic()
    while time.monotonic() - before < 4:
        if (target / name).is_file() and (target / name).read_bytes() == new:
            break
        time.sleep(0.1)
    match = (target / name).is_file() and (target / name).read_bytes() == new
    print("Final", manager, kind, "matched", match, "return", code)
    assert active and code == 0 and match and (source / name).read_bytes() == new


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    else:
        run(*sys.argv[1:])
