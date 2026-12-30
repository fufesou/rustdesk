"""Exercise the RustDesk native drop source in a private, nested Mutter desktop."""
import os
from pathlib import Path
import subprocess as sp
import time

ROOT = Path.home()
SOCKET = "wayland-lab"
SIZE = 2_097_201
TIMEOUT = 20


def wait_for(child, ready, label):
    end = time.monotonic() + TIMEOUT
    while time.monotonic() < end:
        if child.poll() is not None:
            raise RuntimeError(f"{label} exited with {child.returncode}")
        if ready():
            return
        time.sleep(0.1)
    raise TimeoutError(label)


def offer(source):
    folder = source / "bundle"
    (folder / "empty").mkdir(parents=True)
    data = (bytes(range(251)) * (SIZE // 251 + 1))[:SIZE]
    (folder / "résumé 测试.bin").write_bytes(data)
    (source / "hello world.txt").write_bytes(b"")
    return data


def verify(destination, data):
    folder = destination / "bundle"
    binary = folder / "résumé 测试.bin"
    assert not binary.is_symlink() and binary.read_bytes() == data
    assert (destination / "hello world.txt").read_bytes() == b""
    assert not list((folder / "empty").iterdir())
    assert "rustdesk-drop-" not in Path("/proc/self/mountinfo").read_text()
    print(f"Verified native Wayland, {len(data)} bytes, empty file and folder, FUSE cleanup")


def exercise():
    source, destination = ROOT / "source", ROOT / "destination"
    destination.mkdir()
    data = offer(source)
    trace = ROOT / "nautilus.log"
    manager = ["nautilus", "--new-window", str(destination)]
    env = dict(os.environ, WAYLAND_DISPLAY=SOCKET, GDK_BACKEND="wayland")
    with trace.open("wb") as log, sp.Popen(
        manager, env=dict(env, WAYLAND_DEBUG="client"), stdout=log, stderr=log
    ) as files:
        try:
            wait_for(files, lambda: b"attach(wl_buffer" in trace.read_bytes(), "Nautilus")
            case = "server::input_service::wayland_inbound"
            result = sp.run(
                [os.environ["DROP_TEST"], case, "--exact", "--nocapture"],
                env=dict(env, DROP_SOURCE=str(source)),
                text=True, stdout=sp.PIPE, timeout=55, check=True,
            )
            assert "1 passed" in result.stdout
            assert b"wl_data_device" in trace.read_bytes() and b".drop()" in trace.read_bytes()
            wait_for(files, lambda: (destination / "bundle" / "empty").is_dir()
                     and (destination / "hello world.txt").exists(), "destination")
            verify(destination, data)
        finally:
            files.terminate()


if __name__ == "__main__":
    assert ROOT == Path(os.environ["XDG_RUNTIME_DIR"]) and ROOT.name.startswith("wayland-")
    assert os.environ["DISPLAY"].startswith(":")
    with sp.Popen(["mutter", "--nested", "--wayland", "--no-x11",
                   "--wayland-display", SOCKET]) as compositor:
        try:
            wait_for(compositor, lambda: (ROOT / SOCKET).is_socket(), "Mutter")
            exercise()
        finally:
            compositor.terminate()
