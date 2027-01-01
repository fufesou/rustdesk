"""Use the X11 desktop launcher to test Release drops under measured file limits."""

import os
from pathlib import Path
import resource
import secrets
import subprocess as sp
import sys

HOME = Path.home()
APP = Path(__file__).resolve().parents[2] / "flutter/build/linux/x64/release/bundle/rustdesk"
VIEWER_LOG = HOME / "viewer.stderr"
LIMIT = 1024
TRANSFER_TIMEOUT = 120


def instrument():
    client = Path("src/client/io_loop/drop_files.rs")
    source = client.read_text()
    markers = {
        "let (mut offer, start) = Offer::prepare(paths, x, y)?;": 'eprintln!("RD_OFFER_READY");',
        "fn drop_error(&self, error: &str) {": 'eprintln!("RD_DROP_ERROR {error}");',
    }
    for marker, probe in markers.items():
        assert source.count(marker) == 1
        source = source.replace(marker, marker + "\n" + probe)
    client.write_text(source)


def viewer():
    assert os.environ["DISPLAY"] == os.environ["VIEWER_DISPLAY"]
    assert HOME.is_relative_to(os.environ["RUNNER_TEMP"])
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if os.environ["SCENARIO"] != "nofile-default":
        resource.setrlimit(resource.RLIMIT_NOFILE, (LIMIT, hard))
    with VIEWER_LOG.open("x") as output:
        print("Desktop entry limits", *resource.getrlimit(resource.RLIMIT_NOFILE), file=output, flush=True)
        os.dup2(output.fileno(), 1)
        os.dup2(output.fileno(), 2)
    password = os.environ.pop("DROP_LOGIN")
    os.chdir(APP.parent)
    os.execv(APP, [APP, "--connect", os.environ["DROP_PORT"], "--password", password])


def launch(password):
    entry = HOME / "rustdesk.desktop"
    template = Path("res/rustdesk.desktop").read_text()
    # The temporary entry keeps the viewer on its own bus, including after the launcher exits.
    command = f'Exec=/usr/bin/dbus-run-session -- /usr/bin/python3 "{Path(__file__).resolve()}" --viewer'
    assert "Exec=rustdesk %u" in template
    entry.write_text(template.replace("Exec=rustdesk %u", command, 1))
    env = dict(os.environ, DISPLAY=os.environ["VIEWER_DISPLAY"], DROP_PORT=session.PORT,
               DROP_LOGIN=password, RUST_LOG="info,librustdesk::ui_session_interface=debug")
    sp.run(["gio", "launch", entry], check=True, env=env, timeout=10)


def logs():
    files = list((HOME / ".local/share/logs").rglob("*.log"))
    return "\n".join(f.read_text(errors="replace") for f in files)


def connected():
    return bool(session.command("ss", "-Htn", "state", "established", "sport", "=", ":21118"))


def login():
    password = secrets.token_hex(12)
    session.configure(password)
    session.DEST.mkdir()
    with session.LOG.open("ab") as out:
        server = sp.Popen([APP, "--server"], cwd=APP.parent, stdout=out, stderr=out)
    session.wait_for("direct service", lambda: ":21118" in session.command("ss", "-ltn"))
    assert server.poll() is None
    launch(password)
    session.wait_for("viewer entry", lambda: VIEWER_LOG.is_file() and VIEWER_LOG.stat().st_size)
    print(VIEWER_LOG.read_text(errors="replace").splitlines()[0])
    session.wait_for("login", lambda: "handle_peer_info :" in logs(), 50)
    session.wait_for("first frame", lambda: "Received first video frame" in logs())
    assert "has_file_drop" in logs() and connected()
    return session.layout()


def measure(window):
    pid = session.controller("xdotool", "getwindowpid", window.window)
    assert pid.isdecimal()
    proc = Path("/proc") / pid
    assert (proc / "exe").samefile(APP)
    line = next(s for s in (proc / "limits").read_text().splitlines() if s.startswith("Max open files"))
    soft, hard = map(int, line.split()[3:5])
    opened = len(list((proc / "fd").iterdir()))
    case = os.environ["SCENARIO"].removeprefix("nofile-")
    if case == "default":
        count = LIMIT
    else:
        assert soft == LIMIT, "Viewer changed the requested soft limit"
        count = soft - opened - int(case.removeprefix("spare")) if case.startswith("spare") else int(case)
    print("Release viewer soft", soft, "hard", hard, "open", opened, "nonempty files", count)
    return proc, count


def result(proc, target, count):
    if not (proc / "exe").exists() or "RD_DROP_ERROR" in VIEWER_LOG.read_text(errors="replace"):
        return True
    return target.is_dir() and not session.mounts() and len(list(target.iterdir())) == count


def verify():
    window = login()
    proc, count = measure(window)
    source = HOME / "large"
    target = session.DEST / source.name
    source.mkdir()
    for i in range(count):
        (source / str(i)).write_bytes(str(i).encode())
    assert not target.exists() and not session.mounts()
    try:
        session.controller_drag([source], window)
        session.wait_for("completed drop or viewer failure", lambda: result(proc, target, count), TRANSFER_TIMEOUT)
    finally:
        print("Viewer alive", (proc / "exe").exists(), "TCP established", connected(),
              "active mounts", len(session.mounts()), "destination files",
              len(list(target.iterdir())) if target.is_dir() else 0)
    assert (proc / "exe").exists() and connected() and not session.mounts()
    assert logs().count("handle_peer_info :") == 1
    assert "RD_DROP_ERROR" not in VIEWER_LOG.read_text(errors="replace")
    for i in range(count):
        assert (source / str(i)).read_bytes() == (target / str(i)).read_bytes() == str(i).encode()
    print("Verified desktop Release drop, all source and destination bytes", count)


def diagnostics():
    stderr = VIEWER_LOG.read_text(errors="replace") if VIEWER_LOG.exists() else ""
    for marker in ("RD_OFFER_READY", "RD_DROP_ERROR", "Too many open files", "panicked at",
                   "src/ipc.rs:", "Failed building the Runtime", "File changed during transfer"):
        print("Viewer stderr marker", marker, stderr.count(marker))
    for marker in ("handle_peer_info :", "has_file_drop", "Received first video frame"):
        print("Application marker", marker, logs().count(marker))


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    if sys.argv[1:] == ["--instrument"]:
        instrument()
    elif sys.argv[1:] == ["--viewer"]:
        viewer()
    else:
        assert HOME.is_relative_to(os.environ["RUNNER_TEMP"]) and os.environ["DISPLAY"] == ":99"
        import x11_session as session
        try:
            verify()
        finally:
            diagnostics()
