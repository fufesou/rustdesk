"""Run only in a disposable X11 session on the file-drop test branch."""
import os
from pathlib import Path
import secrets
import subprocess as sp
import time

from x11_review import (
    COPY_IDLE_SECONDS, NEW, OLD, PROMPT_MARGIN, click_busy_button, conflict, prompt_button,
)
from x11_session import (
    DEST, HEIGHT, HOME, PORT, WIDTH, Gdk, Viewer, controller, controller_drag, login,
    logs, mounts, position, rejection_visible, start, wait_for,
)

# Only the public certificate for the dialog reviewer goes on the runner.
RECIPIENT = b"""-----BEGIN CERTIFICATE-----
MIIDyzCCAjOgAwIBAgIJAOf3L6yuyeL+MA0GCSqGSIb3DQEBCwUAMCUxIzAhBgNV
BAMTGlJ1c3REZXNrIDE3OTQ0IHRlc3QgZGlhbG9nMB4XDTI2MTIzMDA4MjUyNloX
DTI3MDEwMzA4MjUyNlowJTEjMCEGA1UEAxMaUnVzdERlc2sgMTc5NDQgdGVzdCBk
aWFsb2cwggGiMA0GCSqGSIb3DQEBAQUAA4IBjwAwggGKAoIBgQCozrRabnpiVLth
8fdepzeJWc6R9fyMvw6CTxhiBU2mqGY5rmBTtfSLcfrUFk74EtdcT3NISyi/Jo5e
s0wvXQEGt80GmJwB1R6RFtkGXvEJcjXZTeQCMOBiI696WeKpCu/cw2lkekbW9tGA
ApztYHGogQBkW0GarNMN8g9m1ybHFr+B1hjhrzqgIyt+NQrpbFJCXp//xw/cYkxl
AXJLUPvrUk8pJesJgreT0lTvhJm6cx5lxJ9pYsngkGe+qzxRdisu+qbg4tqhWQzo
ZuOZCoppl80Iu5ombQpQop5z4Pphf+s+dAtxmDDigr0LD8q7GMBspUPslyoeYtFk
zU/sEWbsG6bAgD3Vyb8u0aOGMCcWSwbeQFbWHBuKOb94zOuYEJ+1al84aOYMeDTL
x8+pn699J24Ie79M/9m6A1Mr0fGQcqGB9+dMi74WHzZAIRVQV8eZXy2m7tD5p6xM
4Ri5rxUrHMhD/yb+bwIpSMHgOvXOSN+c2z4Me5hk31fuTe68lw0CAwEAATANBgkq
hkiG9w0BAQsFAAOCAYEAX8AHOzXUucOIHZd0Vdb/6H/t7oAKL1cJ6k/1nZ/cC9aA
1hRjg9QaFTG+CH3D6MtZQdswjCg/NVFG1nHhD4rx6WG7RDYfuSQ+0Uqg//wp7lcS
QwbrUwQ15YVRTWEm6px6YK7ryZpxT8jAGErCIgwV1nKuUiWiyU4NhtUVd6vgEvd5
xplU8NpWU/CX/UO8fyygNK8aRVbgQ+zAz0SHpyr4TY7GCqGDVEYfBsbvInniwgUX
C17JfHIPbAvkpWroMtHqEYZjm0MtCcWgWAMK3jpkS3IGrIMuoXh3sioPstxem638
4fZEYLco9RTRUONR0cIhKPUg0JvSft71VaMuHC92bF6vJJrOhYSTUhHH1VVfEupi
Lb/Pqy30mXVYjE/0mPWgGVU2BOxZ+tnp7oY2zJ4ZBgYgi8CTH1aUsOkMfcwrvkCo
/l8h2HHtgq6DJ/g/keyzdx3mYynu6pxZav/O5iElTJuizWRaQ9NbxCpSAt+Aw7DF
bmafPcCJJlSQENMVZXTi
-----END CERTIFICATE-----
"""
BORDER = 2
WHITE = b"\xff\xff\xff"
CONFLICT = "middle.txt"


def capture_dialog(viewer):
    root = viewer.screen.get_root_window()
    left = viewer.point[0] - WIDTH // 12
    top = viewer.point[1] - HEIGHT // 5
    width, height = WIDTH * 2 // 3, HEIGHT // 3
    # The dimmed viewer is darker than the dialog's white background.
    area = Gdk.pixbuf_get_from_window(root, left, top, width, height)
    pixels, stride = area.get_pixels(), area.get_rowstride()
    assert area.get_n_channels() == len(WHITE)
    rows = [pixels[y * stride:y * stride + width * len(WHITE)] for y in range(height)]
    spans = [(y, row.index(WHITE), row.rindex(WHITE))
             for y, row in enumerate(rows) if WHITE in row]
    x = min(line[1] for line in spans) // len(WHITE) - BORDER
    y = spans[0][0] - BORDER
    w = max(line[2] for line in spans) // len(WHITE) + 1 + BORDER - x
    h = spans[-1][0] + 1 + BORDER - y
    assert x > 0 and y > 0 and x + w < width and y + h < height, (x, y, w, h)
    frame = Gdk.pixbuf_get_from_window(root, left + x, top + y, w, h)
    cert = HOME / "recipient.pem"
    cert.write_bytes(RECIPIENT)
    image = HOME / "dialog.png"
    assert frame.savev(str(image), "png", [], [])
    dest = Path(os.environ["RUNNER_TEMP"]) / "drop-dialog.cms"
    sp.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc", "-outform", "DER",
            "-in", image, "-out", dest, cert], check=True, timeout=10)
    print("Captured and encrypted only the busy dialog", w, h)


def dialog():
    viewer = login()
    source, target = conflict(viewer)
    retry = HOME / "second.txt"
    retry.write_bytes(NEW)
    assert not rejection_visible(viewer)
    controller_drag([retry], viewer)
    wait_for("busy dialog", lambda: rejection_visible(viewer), 10)
    assert len(mounts()) == 1 and not (DEST / retry.name).exists()
    capture_dialog(viewer)
    click_busy_button(viewer, "Continue")
    wait_for("closed busy dialog", lambda: not rejection_visible(viewer), 5)
    assert len(mounts()) == 1 and target.read_bytes() == OLD
    assert prompt_button().do_action(0)
    wait_for("original copy", lambda: target.is_file() and target.read_bytes() == NEW and not mounts())
    assert source.read_bytes() == NEW and not (DEST / retry.name).exists()
    print("Verified Continue preserved the first drop and Replace copied the original offer")


def second_viewer(first, password):
    def windows():
        return set(controller("xdotool", "search", "--onlyvisible", "--name",
                              r"127\.0\.0\.1").splitlines())

    before = windows()
    frames = logs().count("Received first video frame")
    client = start("--connect", PORT, "--password", password)
    wait_for("second viewer frame", lambda: logs().count("Received first video frame") > frames)
    win, = wait_for("independent viewer", lambda: windows() - before)
    assert client.poll() is None and win != first.window
    position(win, 10, controller)
    geom = dict(kv.split("=") for kv in
                controller("xdotool", "getwindowgeometry", "--shell", win).splitlines())
    second = Viewer(win, (int(geom["X"]) + WIDTH // 4, int(geom["Y"]) + HEIGHT * 11 // 20),
                    first.screen)
    retry = HOME / "second.txt"
    retry.write_bytes(NEW)
    assert not rejection_visible(second)
    controller_drag([retry], second)
    wait_for("other viewer rejection", lambda: rejection_visible(second), 10)
    assert not (DEST / retry.name).exists() and len(mounts()) == 1
    assert not rejection_visible(first)
    print("A second connected viewer was refused while the first drop stayed mounted")
    return second, retry


def skip():
    password = secrets.token_hex(12)
    viewer = login(password)
    original = DEST / CONFLICT
    original.write_bytes(OLD)
    files = {HOME / name: NEW + name.encode() for name in ("first.txt", CONFLICT, "third.txt")}
    for path, data in files.items():
        path.write_bytes(data)
    controller_drag(list(files), viewer)
    button = wait_for("Nautilus Skip button", lambda: prompt_button("Skip"), 12)
    assert len(mounts()) == 1 and button.do_action(0)
    clicked = time.monotonic()

    def copied():
        return all((DEST / p.name).is_file() and (DEST / p.name).read_bytes() == data
                   for p, data in files.items() if p.name != CONFLICT)

    wait_for("both non-conflicting files", copied, 15)
    print("After Skip, copied both neighbors in", round(time.monotonic() - clicked, 2),
          "seconds, old file preserved", original.read_bytes() == OLD, "mounted", bool(mounts()))
    assert original.read_bytes() == OLD and not rejection_visible(viewer)
    if mounts():
        try:
            second, retry = second_viewer(viewer, password)
        finally:
            wait_for("unmount after Skip", lambda: not mounts(), COPY_IDLE_SECONDS + PROMPT_MARGIN)
            elapsed = time.monotonic() - clicked
            print("Unmount after Skip in", round(elapsed, 1), "seconds")
            if elapsed >= COPY_IDLE_SECONDS - PROMPT_MARGIN:
                wait_for("timeout error after Skip", lambda: rejection_visible(viewer), PROMPT_MARGIN)
                assert elapsed < COPY_IDLE_SECONDS + PROMPT_MARGIN
            print("First viewer error after Skip", rejection_visible(viewer))
            assert copied() and original.read_bytes() == OLD
            assert all(p.read_bytes() == data for p, data in files.items())
        controller("xdotool", "windowactivate", "--sync", second.window, "key", "Return")
        wait_for("other viewer dialog closed", lambda: not rejection_visible(second))
        controller_drag([retry], second)
        target = DEST / retry.name
        wait_for("other viewer retry", lambda: target.is_file() and not mounts(), 15)
        assert target.read_bytes() == retry.read_bytes() == NEW
        print("Verified successful retry by the second viewer after unmount")
    assert copied() and original.read_bytes() == OLD
    assert all(p.read_bytes() == data for p, data in files.items())


def dolphin():
    from x11 import command

    password = secrets.token_hex(12)
    viewer = login(password)
    pattern = bytes(range(251))
    samples = [(f"sample-{size}", (pattern * (size // len(pattern) + 1))[:size])
               for size in (600_000, 10_000_000, 20_000_000)]
    for name, data in [*samples, ("next.txt", NEW)]:
        source, target = HOME / name, DEST / name
        source.write_bytes(data)
        assert not mounts() and not target.exists() and not rejection_visible(viewer)
        command("xdotool", "keydown", "ctrl")
        try:
            controller_drag([source], viewer)
            wait_for("Dolphin copy", lambda: target.is_file() and target.read_bytes() == data, 15)
        finally:
            command("xdotool", "keyup", "ctrl")
        copied = time.monotonic()
        assert source.read_bytes() == data
        print("Dolphin copied", len(data), "bytes in the Flutter session", flush=True)
        try:
            wait_for("unmount after a completed copy", lambda: not mounts(), 5)
        except RuntimeError:
            print("Still mounted after copying", len(mounts()), flush=True)
            second_viewer(viewer, password)
            wait_for("idle cleanup", lambda: not mounts(), COPY_IDLE_SECONDS + PROMPT_MARGIN)
            wait_for("viewer timeout error", lambda: rejection_visible(viewer), PROMPT_MARGIN)
            assert target.read_bytes() == data
            print("Visible error after a correct copy in", round(time.monotonic() - copied, 2),
                  "seconds, mounts", len(mounts()), flush=True)
            raise
        print("Mount released after", round(time.monotonic() - copied, 2), "seconds")
    assert not rejection_visible(viewer) and logs().count("handle_peer_info :") == 1
    print("Verified four consecutive drops in the same Flutter session with Dolphin")


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true" and HOME.is_relative_to(os.environ["RUNNER_TEMP"])
    assert os.environ["DISPLAY"] == ":99" and not mounts()
    {"dialog": dialog, "skip": skip, "dolphin": dolphin}[os.environ["SCENARIO"]]()
    assert not mounts()
