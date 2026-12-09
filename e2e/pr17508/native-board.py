"""Verify the system pasteboard in the interactive Windows or macOS runner session."""
import os
import subprocess
import sys
from pathlib import Path

from common import record, summary, wait_for

PROBE_TIMEOUT = 15
MARKER = "RustDesk clipboard QA — café"
WINDOWS_CLIPBOARD = {
    "read": "[Console]::Write([Windows.Forms.Clipboard]::GetText())",
    "write": "[Windows.Forms.Clipboard]::SetText([Console]::In.ReadToEnd())",
    "clear": "[Windows.Forms.Clipboard]::Clear()",
}


def clipboard(operation, value=""):
    if sys.platform == "win32":
        script = (
            "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Windows.Forms;"
            "[Console]::InputEncoding = [Text.Encoding]::UTF8; [Console]::OutputEncoding = [Text.Encoding]::UTF8;"
            + WINDOWS_CLIPBOARD[operation]
        )
        args = ["powershell.exe", "-NoProfile", "-Sta", "-Command", script]
    elif operation == "clear":
        args = ["osascript", "-l", "JavaScript", "-e",
                "ObjC.import('AppKit'); $.NSPasteboard.generalPasteboard.clearContents;"]
    elif operation == "write":
        args = ["pbcopy"]
    else:
        args = ["pbpaste"]
    result = subprocess.run(args, input=value, capture_output=True, encoding="utf-8", check=True, timeout=PROBE_TIMEOUT)
    return result.stdout


def app_binary():
    path = Path(os.environ["RUNNER_TEMP"]) / "native-clipboard-app"
    if sys.platform == "win32":
        return path / "rustdesk.exe"
    subprocess.run(["tar", "-xzf", path / "clipboard-macos.tar.gz", "-C", path], check=True, timeout=PROBE_TIMEOUT)
    return path / "RustDesk.app/Contents/MacOS/RustDesk"


def run():
    try:
        binary = app_binary()
        version = subprocess.run([binary, "--version"], capture_output=True, encoding="utf-8", check=True,
                                 timeout=PROBE_TIMEOUT).stdout
        if not version.strip():
            raise AssertionError("The verified package did not print a version")
        clipboard("write", MARKER)
        wait_for("Native clipboard did not paste the test value", lambda: clipboard("read") == MARKER)
        clipboard("clear")
        wait_for("Native clipboard did not clear", lambda: clipboard("read") == "")
        record(f"{os.environ['RUNNER_OS']} local native clipboard and package preflight")
    finally:
        summary()


if __name__ == "__main__":
    run()
