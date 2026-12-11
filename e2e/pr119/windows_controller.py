"""Verify click-approved desktop and terminal sessions on a disposable runner."""

import hashlib
from pathlib import Path
import re
import socket
import sys
import time
import uuid

import zstandard

from controller import Session, proto


ADDRESS = ("127.0.0.1", 21118)
ESCAPE_SEQUENCE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07)")


def receive_text(message, expected):
    if message.HasField("multi_clipboards"):
        clips = message.multi_clipboards.clipboards
    elif message.HasField("clipboard"):
        clips = [message.clipboard]
    else:
        return False
    for clip in clips:
        if clip.format == proto.Text:
            content = clip.content
            if clip.compress:
                content = zstandard.ZstdDecompressor().decompress(content)
            if content == expected:
                return True
    return False


def approve(session, pending):
    session.wait_for("login challenge", lambda msg: msg.HasField("hash"))
    login = proto.LoginRequest(
        username=ADDRESS[0], my_id="rd119-test", my_name="Desktop IPC test",
        my_platform="Windows", version="1.5.5", session_id=uuid.uuid4().int >> 65,
        option=proto.OptionMessage(
            disable_audio=proto.OptionMessage.Yes,
            supported_decoding=proto.SupportedDecoding(ability_vp8=1, prefer=proto.SupportedDecoding.VP8),
        ),
    )
    session.send(proto.Message(login_request=login))
    reply = session.wait_for("approval prompt", lambda msg: msg.HasField("login_response"))
    if reply.login_response.error != "No Password Access":
        raise AssertionError("The host did not require the desktop user's approval")
    pending.touch()
    approved = session.wait_for("desktop approval", lambda msg: msg.HasField("login_response"))
    if not approved.login_response.HasField("peer_info"):
        raise AssertionError("CM approval did not activate the connection")


def verify_clipboard(session, state):
    marker = "rd119-" + uuid.uuid4().hex
    publish_marker(state / "copy", marker)
    session.wait_for("exact host clipboard text", lambda msg: receive_text(msg, marker.encode("ascii")))
    print("PASS: the controller received the exact new text copied on the signed-in desktop", flush=True)


def publish_marker(path, marker):
    marker_file = path.with_suffix(".tmp")
    marker_file.write_text(marker, encoding="ascii")
    marker_file.replace(path)


def verify_host_clipboard(session, state):
    marker = "rd119-controller-" + uuid.uuid4().hex
    publish_marker(state / "copy-to-host", marker)
    clipboard = proto.Clipboard(format=proto.Text, content=marker.encode("ascii"))
    session.send(proto.Message(multi_clipboards=proto.MultiClipboards(clipboards=[clipboard])))
    wait_for_desktop_signal(state, "copy-to-host-ok", "the exact controller clipboard text")
    print("PASS: the signed-in desktop received the exact new text sent by the controller", flush=True)


def wait_for_desktop_signal(state, filename, label):
    deadline = time.monotonic() + 20
    while not (state / filename).is_file():
        error = state / "desktop-error"
        if error.is_file():
            raise RuntimeError(error.read_text(encoding="utf-8"))
        if time.monotonic() > deadline:
            raise TimeoutError(f"The signed-in desktop did not observe {label}")
        time.sleep(0.1)


def verify_terminal(session, state):
    challenge = session.wait_for("login challenge", lambda msg: msg.HasField("hash")).hash
    password = (state.parent / "rustdesk-password").read_bytes()
    salted = hashlib.sha256(password + challenge.salt.encode()).digest()
    response = hashlib.sha256(salted + challenge.challenge.encode()).digest()
    login = proto.LoginRequest(
        username=ADDRESS[0], my_id="rd119-terminal", my_name="Terminal IPC test",
        my_platform="Windows", version="1.5.5", session_id=uuid.uuid4().int >> 65,
        password=response, terminal=proto.Terminal(),
    )
    session.send(proto.Message(login_request=login))
    reply = session.wait_for("terminal login response", lambda msg: msg.HasField("login_response")).login_response
    if not reply.HasField("peer_info"):
        raise AssertionError(f"The authenticated terminal login was rejected: {reply.error}")
    session.send(proto.Message(terminal_action=proto.TerminalAction(open=proto.OpenTerminal(rows=30, cols=100))))
    reply = session.wait_for("terminal opened", lambda msg: msg.terminal_response.HasField("opened"))
    if not reply.terminal_response.opened.success:
        raise AssertionError(reply.terminal_response.opened.message)
    wait_for_desktop_signal(state, "helper-ok", "the installed host's terminal helper")
    marker = f"ipc-ok-{uuid.uuid4().hex}".encode("ascii")
    session.send(proto.Message(terminal_action=proto.TerminalAction(
        data=proto.TerminalData(data=b"echo " + marker + b"\r"),
    )))
    output = bytearray()

    def received_echo(message):
        terminal = message.terminal_response
        if terminal.HasField("error"):
            raise RuntimeError(terminal.error.message)
        if not terminal.HasField("data"):
            return False
        chunk = terminal.data
        output.extend(zstandard.ZstdDecompressor().decompress(chunk.data) if chunk.compressed else chunk.data)
        return marker in ESCAPE_SEQUENCE.sub(b"", output).splitlines()

    session.wait_for("terminal output with the exact marker on its own line", received_echo)
    print("PASS: the installed standard-user terminal helper carried input and returned the command output", flush=True)


def main():
    state = Path(sys.argv[1])
    scenario = sys.argv[2]
    with socket.create_connection(ADDRESS, timeout=20) as sock:
        session = Session(sock)
        if scenario == "Terminal":
            verify_terminal(session, state)
        else:
            approve(session, state / "pending")
            print("PASS: approval in the standard user's real CM activated the loopback desktop session", flush=True)
            if scenario in {"Installed", "InstalledFlutter"}:
                verify_clipboard(session, state)
            if scenario == "InstalledFlutter":
                verify_host_clipboard(session, state)
        session.disconnect()


if __name__ == "__main__":
    main()
