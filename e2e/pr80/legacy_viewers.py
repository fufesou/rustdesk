"""Exercise the logical cursor in released Flutter and Sciter viewers."""

import json
from pathlib import Path
import secrets
import sys
import tempfile

from assertions import Scene, shape_pixels, validate_raster
from desktop import ADDRESS, Desktop, run, wait_for
from inputs import DOWNLOAD_TIMEOUT, command, sha256
from matrix import Case, PROTOCOL_FIXTURE
from protocol import replay_peer
from scene import MARKERS, video_markers
from variants import OUTER_SHAPE, dual_sources, protocol_click
from x11 import cursor_image, frame


RELEASES = {
    "1.2.3": ("rustdesk-1.2.3-x86_64.deb", "bfa6ba63b2745ace87b2cdd4900de59dca339272a8fdf60a80f1702036b71178"),
    "1.3.9": ("rustdesk-1.3.9-x86_64-sciter.deb", "499e14fbce0001c6be8f38b4498e6c5af2b200bf9b8830d7d08498e265beb411"),
}


def measure(viewer, peer):
    # The releases use different window titles and chrome. Locate the video on the private desktop.
    def video():
        image = frame(viewer.display)
        points = video_markers(image)
        if points:
            return Scene((0, 0, *image.size), image, points)

    def logical_cursor():
        cursor = cursor_image(viewer.display)
        if all(shape_pixels(cursor, OUTER_SHAPE)):
            return cursor

    shot = wait_for("No video in released viewer", video)
    for point, _ in reversed(MARKERS):
        viewer.xdo("mousemove", *shot.screen_point(point))
    outer, physical = dual_sources()
    wire = peer.show_variants(outer=outer, physical=physical)
    cursor = wait_for("The released viewer did not select the logical image", logical_cursor)
    validate_raster(cursor, outer, OUTER_SHAPE, shot.ratio)
    return {"wire": wire, "cursor": cursor.evidence(), "input": protocol_click(viewer, peer, shot)}


def check_release(root, version):
    name, digest = RELEASES[version]
    deb = root / name
    command("gh", "release", "download", version, "-R", "rustdesk/rustdesk",
            "-p", name, "-D", root, timeout=DOWNLOAD_TIMEOUT)
    if sha256(deb) != digest:
        raise ValueError(f"Unexpected SHA-256 for {name}")
    app = root / version
    run("dpkg-deb", "-x", deb, app)
    password = secrets.token_hex(16)
    with Desktop(app, "viewer", 100) as viewer, replay_peer(password, capture_mouse=True) as peer:
        viewer.configure(password)
        viewer.peer_options(Case(name, "dual", controller=version, host=PROTOCOL_FIXTURE, zoom=True))
        if "sciter" in name:
            # Sciter locates its shared library under APPDIR and takes a positional password.
            viewer.launch("/usr/bin/env", f"APPDIR={app}", app / "usr/share/rustdesk/rustdesk",
                          "--connect", ADDRESS, password)
        else:
            viewer.launch(app / "usr/lib/rustdesk/rustdesk", "--connect", ADDRESS, "--password", password)
        return {"package": name, "sha256": digest, **measure(viewer, peer)}


if __name__ == "__main__":
    folder = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="pr80-viewers-"))
    folder.chmod(0o755)
    for release in RELEASES:
        result = check_release(folder, release)
        print(result["package"], result["cursor"]["size"], result["input"])
        (Path(sys.argv[1]) / f"viewer-{release}.json").write_text(json.dumps(result, indent=2) + "\n")
