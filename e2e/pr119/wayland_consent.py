"""Approve the visible screen-sharing request with the disposable VM's keyboard."""

from contextlib import contextmanager
import csv
import json
import socket
import subprocess
import time


CONSENT_TIMEOUT = 20
DIALOG_CLOSE_TIMEOUT = 8
QMP_ABSOLUTE_MAX = 0x7FFF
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


def share_is_visible(words):
    for left in (position for text, position in words if text == "cancel"):
        for right in (position for text, position in words if text == "share"):
            if left[0] < right[0] and abs(left[1] - right[1]) <= max(left[2], right[2]):
                return True
    return False


def confirm_dialog(stream, image):
    # GNOME's portal labels the Share button with the Alt+S mnemonic.
    keys = [{"type": "qcode", "data": name} for name in ("alt", "s")]
    qmp(stream, "send-key", keys=keys)
    deadline = time.monotonic() + DIALOG_CLOSE_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.3)
        qmp(stream, "screendump", filename=str(image))
        if not share_is_visible(read_words(image)):
            print("The guest's screen-sharing dialog closed after pressing Share", flush=True)
            return
    raise RuntimeError("The guest's screen-sharing dialog stayed open after pressing Share")


@contextmanager
def virtual_console(monitor):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect(str(monitor))
        with sock.makefile("rwb") as stream:
            if "QMP" not in json.loads(stream.readline()):
                raise RuntimeError("The virtual console did not send a QMP greeting")
            qmp(stream, "qmp_capabilities")
            yield stream


def focus_guest_target(monitor):
    motion = [
        {"type": "abs", "data": {"axis": "x", "value": QMP_ABSOLUTE_MAX * 3 // 8}},
        {"type": "abs", "data": {"axis": "y", "value": QMP_ABSOLUTE_MAX // 2}},
    ]
    press = {"type": "btn", "data": {"button": "left", "down": True}}
    release = {"type": "btn", "data": {"button": "left", "down": False}}
    with virtual_console(monitor) as stream:
        qmp(stream, "input-send-event", events=motion + [press])
        qmp(stream, "input-send-event", events=[release])


def approve_screen_share(monitor):
    image = monitor.with_suffix(".ppm")
    deadline = time.monotonic() + CONSENT_TIMEOUT
    visible_labels = set()
    with virtual_console(monitor) as stream:
        while time.monotonic() < deadline:
            qmp(stream, "screendump", filename=str(image))
            words = read_words(image)
            visible_labels.update(text for text, _ in words)
            if share_is_visible(words):
                confirm_dialog(stream, image)
                return
            time.sleep(0.3)
    labels = ", ".join(sorted(visible_labels)) or "none"
    raise RuntimeError(f"Could not find the guest program's Share button; recognized labels: {labels}")
