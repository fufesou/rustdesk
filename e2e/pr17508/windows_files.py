"""Verify Windows Shell paste and file clipboard teardown across two sessions."""
import subprocess
import tempfile
import time
from pathlib import Path

from common import TEMP, record, wait_for
from native_board import clipboard

SOURCE = "clipboard-windows-file-source"
OBSERVER = "clipboard-windows-file-observer"
DESCRIPTOR = "FileGroupDescriptorW"
FILE_NAME = "rd-clipboard-file.txt"
FILE_CONTENTS = b"RustDesk clipboard file transfer\r\n"
SESSION_TIMEOUT = 90
POWERSHELL_TIMEOUT = 20
RETENTION_SECONDS = 3
PROBE = "RD-QA-observer-connect"
READY = "RD-QA-observer-ready"
START = "RD-QA-retain-other-host-text"
CLOSED = "RD-QA-file-session-closed"
CONFIRMED = "RD-QA-observer-retained"


def powershell(script, value=""):
    setup = ("$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Windows.Forms; "
             "[Console]::InputEncoding=[Text.Encoding]::UTF8; [Console]::OutputEncoding=[Text.Encoding]::UTF8; ")
    args = ["powershell.exe", "-NoProfile", "-Sta", "-Command", setup + script]
    return subprocess.run(args, input=value, encoding="utf-8", capture_output=True,
                          timeout=POWERSHELL_TIMEOUT, check=True).stdout.strip()


def has_descriptor():
    formats = powershell("$data=[Windows.Forms.Clipboard]::GetDataObject(); if ($data) {$data.GetFormats($false)}")
    return DESCRIPTOR in formats.splitlines()


def copy_file(path):
    powershell("$paths=New-Object System.Collections.Specialized.StringCollection; "
               "[void]$paths.Add([Console]::In.ReadToEnd()); [Windows.Forms.Clipboard]::SetFileDropList($paths)", str(path))


def paste_file(directory):
    powershell("$shell=New-Object -ComObject Shell.Application; $folder=$shell.NameSpace([Console]::In.ReadToEnd()); "
               "if (!$folder) {throw 'Windows Shell could not open the paste destination'}; "
               "$folder.Self.InvokeVerb('paste')", str(directory))


def expect_text(value):
    wait_for(f"Windows did not paste {value!r}", lambda: clipboard("read") == value, SESSION_TIMEOUT)


def source():
    directory = TEMP / "clipboard-file-source"
    directory.mkdir()
    path = directory / FILE_NAME
    path.write_bytes(FILE_CONTENTS)
    expect_text(START)
    copy_file(path)
    record("The Windows file source received the clipboard synchronization marker and offered a real file")


def observer():
    expect_text(PROBE)
    clipboard("write", READY)
    expect_text(START)

    def observed_close():
        value = clipboard("read")
        if value not in (START, CLOSED):
            raise AssertionError(f"The active Windows host lost its text during the other session's teardown: {value!r}")
        return value == CLOSED

    wait_for("The controller did not confirm the file-session teardown", observed_close, SESSION_TIMEOUT)
    record("The other Windows host retained its text while the file session disconnected")
    clipboard("write", CONFIRMED)
    expect_text("")
    record("A subsequent native clear reached the remaining Windows host")


def received_file(path):
    return path.is_file() and path.read_bytes() == FILE_CONTENTS


def controller(connect, close):
    connect(OBSERVER)
    clipboard("write", PROBE)
    expect_text(READY)
    source_session = connect(SOURCE)
    clipboard("write", START)
    wait_for("Windows did not receive the remote file format", has_descriptor, SESSION_TIMEOUT)
    with tempfile.TemporaryDirectory(prefix="clipboard-paste-", dir=TEMP) as directory:
        path = Path(directory) / FILE_NAME
        paste_file(directory)
        wait_for("Windows Shell did not paste the exact remote file bytes", lambda: received_file(path), SESSION_TIMEOUT)
        record("Windows Shell pasted the remote clipboard file with matching contents")
        close(source_session)
        wait_for("The closed Windows session left its remote file format on the clipboard",
                 lambda: not has_descriptor(), SESSION_TIMEOUT)
        if not received_file(path):
            raise AssertionError("The file pasted to disk changed during clipboard teardown")
        record("Windows removed the closed session's file offer and preserved the pasted file")
    time.sleep(RETENTION_SECONDS)
    clipboard("write", CLOSED)
    expect_text(CONFIRMED)
    clipboard("clear")
