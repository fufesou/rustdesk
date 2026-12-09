"""Exercise clipboard state across real, authenticated RustDesk connections."""
import json
import os
import select
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import desktop
import phone
from common import FORWARD, PASSWORD, PORT, cmd, peer_profile, record, summary, wait_for

NATIVE_CLEAR_API = 28
FORMAT_PROBE = Path(__file__).with_name("x11-formats.py")
FORMAT_RETENTION_SECONDS = 3
FORMAT_OWNER_TIMEOUT = 8


def phone_text(value):
    return phone.probe("read", value)["matches"]


def phone_empty():
    result = phone.probe("read")
    sdk = int(phone.shell("getprop", "ro.build.version.sdk"))
    expected_count = 0 if sdk >= NATIVE_CLEAR_API else 1
    return result["empty"] and result["count"] == expected_count


@contextmanager
def x_clipboard_formats(formats):
    with subprocess.Popen([sys.executable, FORMAT_PROBE, json.dumps(formats)], stdout=subprocess.PIPE,
                          text=True) as owner:
        try:
            if not select.select([owner.stdout], [], [], FORMAT_OWNER_TIMEOUT)[0] or owner.stdout.readline().strip() != "READY":
                raise AssertionError("Native X11 clipboard format owner did not start")
            yield
        finally:
            if owner.poll() is None:
                owner.terminate()


def retained_android_text(value):
    deadline = time.monotonic() + FORMAT_RETENTION_SECONDS
    while time.monotonic() < deadline:
        if not phone_text(value):
            raise AssertionError("Unsupported format replaced the Android clipboard")


def android_formats():
    marker = "RD-QA-KEEP-ON-RICH-OFFER"
    desktop.put(marker)
    phone_equals(marker)
    with ExitStack() as selections:
        selections.enter_context(x_clipboard_formats({"application/x-rustdesk-qa": "unsupported"}))
        retained_android_text(marker)
        record("Unsupported-only X11 clipboard offer preserves Android text")
        selections.enter_context(x_clipboard_formats({"UTF8_STRING": "", "text/rtf": r"{\rtf1 QA}"}))
        retained_android_text(marker)
        record("Empty text accompanying RTF preserves Android text")
        selections.enter_context(x_clipboard_formats({"UTF8_STRING": "", "text/html": "<b>RD-QA-HTML</b>"}))
        wait_for("Android did not receive HTML accompanying empty plain text",
                 lambda: phone.probe("read", "RD-QA-HTML")["htmlMatches"])
        record("Android receives HTML accompanying empty plain text")


def x_equals(value):
    wait_for("Unexpected X11 paste result", lambda: desktop.paste() == value)


def phone_equals(value):
    wait_for("Unexpected Android paste result", lambda: phone_text(value))


def put_phone(value):
    if not phone.probe("put", value)["matches"]:
        raise AssertionError("Android local copy did not paste into the native field")


def phone_connect(settings):
    previous = desktop.authenticated_count()
    phone.connect(settings)
    try:
        wait_for("The X11 host did not authenticate the Android controller",
                 lambda: desktop.established(PORT) and desktop.authenticated_count() > previous, 65)
    except AssertionError as error:
        raise AssertionError(
            f"{error}: direct socket={desktop.established(PORT)}, host log present={desktop.SERVER_LOG.is_dir()}") from error


def phone_disconnect():
    phone.close()
    wait_for("Android controller did not close the direct session", lambda: not desktop.established(PORT))


def live_phone_controller():
    desktop.put("RD-QA-COLD-KEEP")
    phone.probe("clear")
    phone_connect(peer_profile(None, platform="Linux"))
    time.sleep(1.5)
    x_equals("RD-QA-COLD-KEEP")
    record("Empty Android startup preserves the X11 clipboard")
    desktop.put("RD-QA-X-TO-PHONE")
    phone_equals("RD-QA-X-TO-PHONE")
    record("Android pastes text copied in X11")
    put_phone("RD-QA-PHONE-TO-X")
    phone.resume()
    x_equals("RD-QA-PHONE-TO-X")
    record("X11 pastes text copied in the Android foreground")
    phone.probe("clear")
    phone.resume()
    x_equals("")
    record("A native Android clear reaches X11 after RustDesk regains focus")
    put_phone("RD-QA-AFTER-CLEAR")
    phone.resume()
    x_equals("RD-QA-AFTER-CLEAR")
    record("The next Android copy reaches X11")
    desktop.clear()
    wait_for("Native X11 clear did not clear Android", phone_empty)
    record("Native X11 clear empties the Android system clipboard and paste field")
    phone.resume()
    phone_disconnect()


def phone_controller_cleanup(cleanup, *, view=False):
    label = "View Mode" if view else ("enabled" if cleanup else "default off")
    phone_connect(peer_profile(cleanup, platform="Linux", sync=False, view=view))
    desktop.put("RD-QA-X-HOST")
    put_phone("RD-QA-ANDROID-CONTROLLER")
    phone.resume()
    time.sleep(1.2)
    x_equals("RD-QA-X-HOST")
    phone_disconnect()
    x_equals("" if cleanup and not view else "RD-QA-X-HOST")
    phone_equals("RD-QA-ANDROID-CONTROLLER")
    record(f"Android controller disconnect, cleanup {label}: verified both independent clipboards")


def linux_connect(profile):
    phone.resume()
    desktop.controller(profile)
    wait_for("Android did not report an authenticated Linux controller",
             lambda: phone.row(phone.screen(), "Disconnect") is not None, 50)
    wait_for("RustDesk Input is not bound after authenticating the Linux controller", phone.input_bound)


def live_linux_controller():
    linux_connect(peer_profile(None, platform="Android"))
    desktop.put("RD-QA-LINUX-CONTROLLER")
    phone_equals("RD-QA-LINUX-CONTROLLER")
    record("Linux controller text reaches the Android host's native paste field")
    desktop.clear()
    wait_for("Android host did not receive native Linux clear", phone_empty)
    record("Android host receives a native Linux clear")
    desktop.put("RD-QA-HOST-RECOVERY")
    phone_equals("RD-QA-HOST-RECOVERY")
    record("Android host receives another copy after the clear")
    if int(phone.shell("getprop", "ro.build.version.sdk")) >= NATIVE_CLEAR_API:
        android_formats()
    desktop.disconnect()


def linux_controller_cleanup(cleanup, *, view=False):
    label = "View Mode" if view else ("enabled" if cleanup else "default off")
    linux_connect(peer_profile(cleanup, platform="Android", sync=False, view=view))
    desktop.put("RD-QA-X-CONTROLLER")
    put_phone("RD-QA-ANDROID-HOST")
    time.sleep(1.2)
    x_equals("RD-QA-X-CONTROLLER")
    phone_equals("RD-QA-ANDROID-HOST")
    desktop.disconnect()
    if cleanup and not view:
        wait_for("Opted-in disconnect did not empty Android host", phone_empty)
    else:
        phone_equals("RD-QA-ANDROID-HOST")
    x_equals("RD-QA-X-CONTROLLER")
    record(f"Linux controller disconnect, cleanup {label}: verified both independent clipboards")


def run_android_controller():
    server = desktop.host()
    try:
        live_phone_controller()
        phone_controller_cleanup(None)
        phone_controller_cleanup(True)
        phone_controller_cleanup(True, view=True)
    finally:
        server.terminate()
        server.wait(timeout=10)


def run_linux_controller():
    phone.start_host()
    cmd(["adb", "forward", f"tcp:{FORWARD}", f"tcp:{PORT}"])
    live_linux_controller()
    linux_controller_cleanup(None)
    linux_controller_cleanup(True)
    linux_controller_cleanup(True, view=True)


def run():
    print(f"::add-mask::{PASSWORD}", flush=True)
    try:
        sdk = int(phone.shell("getprop", "ro.build.version.sdk"))
        expected = int(os.environ.get("CLIPBOARD_ANDROID_API", sdk))
        if expected != sdk:
            raise AssertionError(f"Expected Android API {expected}, emulator reports {sdk}")
        phone.configure()
        if sdk >= NATIVE_CLEAR_API:
            run_android_controller()
        run_linux_controller()
    finally:
        summary()


if __name__ == "__main__":
    run()
