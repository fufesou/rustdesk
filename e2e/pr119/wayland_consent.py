"""Click the visible Share button using only the disposable VM's virtual tablet."""

import csv
import json
import socket
import subprocess
import time


CONSENT_TIMEOUT = 20
MAX_ABSOLUTE_POSITION = 0x7FFF
PORTAL_LABEL_WORDS = {"allow", "cancel", "choose", "desktop", "remote", "screen", "share"}


def qmp(stream, command, **arguments):
    request = json.dumps({"execute": command, "arguments": arguments})
    stream.write((request + "\n").encode())
    stream.flush()
    while line := stream.readline():
        response = json.loads(line)
        if "return" in response:
            return
        if "error" in response:
            raise RuntimeError(f"The QEMU console rejected {command}")
    raise ConnectionError("The QEMU console closed")


def read_words(image):
    ocr = subprocess.run(
        ["tesseract", image, "stdout", "--psm", "11", "tsv"],
        capture_output=True, text=True, check=True, timeout=5,
    )
    words = []
    for row in csv.DictReader(ocr.stdout.splitlines(), delimiter="\t"):
        text = row["text"].strip().casefold().strip(".,:!")
        if text in PORTAL_LABEL_WORDS:
            x, y, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
            words.append((text, (x + width // 2, y + height // 2, height)))
    return words


def share_button(words):
    for left in (position for text, position in words if text == "cancel"):
        for right in (position for text, position in words if text == "share"):
            if left[0] < right[0] and abs(left[1] - right[1]) <= max(left[2], right[2]):
                return right[:2]
    return None


def click(stream, image, point):
    with image.open("rb") as content:
        if content.readline().strip() != b"P6":
            raise RuntimeError("QEMU did not produce a PPM screenshot")
        dimensions = [int(value) - 1 for value in content.readline().split()]
    move = [
        {"type": "abs", "data": {"axis": axis, "value": value * MAX_ABSOLUTE_POSITION // size}}
        for axis, value, size in zip("xy", point, dimensions, strict=True)
    ]
    qmp(stream, "input-send-event", events=move)
    for down in (True, False):
        qmp(stream, "input-send-event", events=[{"type": "btn", "data": {"button": "left", "down": down}}])


def approve_screen_share(monitor):
    image = monitor.with_suffix(".ppm")
    deadline = time.monotonic() + CONSENT_TIMEOUT
    visible_labels = set()
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect(str(monitor))
        with sock.makefile("rwb") as stream:
            if "QMP" not in json.loads(stream.readline()):
                raise RuntimeError("The virtual console did not send a QMP greeting")
            qmp(stream, "qmp_capabilities")
            while time.monotonic() < deadline:
                qmp(stream, "screendump", filename=str(image))
                words = read_words(image)
                visible_labels.update(text for text, _ in words)
                if point := share_button(words):
                    click(stream, image, point)
                    print("Clicked Share in the guest's screen-sharing dialog", flush=True)
                    return
                time.sleep(0.3)
    labels = ", ".join(sorted(visible_labels)) or "none"
    raise RuntimeError(f"Could not find the guest program's Share button; recognized labels: {labels}")
