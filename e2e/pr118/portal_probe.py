"""Click the real GNOME consent dialog and observe its scroll calls."""

import json
from pathlib import Path
import subprocess
import sys
import time

REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
PORTAL = "org.freedesktop.portal.Desktop"
WAIT_SECONDS = 50
POLL_SECONDS = 0.05


def descendants(node):
    if node is not None:
        yield node
        for index in range(node.get_child_count()):
            yield from descendants(node.get_child_at_index(index))


def approve(ready):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        dialogs = (
            item for item in descendants(Atspi.get_desktop(0))
            if item.get_role() == Atspi.Role.FRAME and item.get_name() == "Remote Desktop"
        )
        for dialog in dialogs:
            for button in descendants(dialog):
                if (button.get_role() == Atspi.Role.PUSH_BUTTON
                        and button.get_name() == "Share"
                        and button.get_state_set().contains(Atspi.StateType.SENSITIVE)
                        and button.do_action(0)):
                    ready.write_text("Approved the Remote Desktop Share dialog\n")
                    return
        time.sleep(POLL_SECONDS)
    raise TimeoutError("GNOME did not present an enabled Remote Desktop Share button")


def observe(log):
    match = f"type='method_call',destination='{PORTAL}',interface='{REMOTE_DESKTOP}'"
    with subprocess.Popen(
        ["busctl", "--user", "--json=short", f"--match={match}", "monitor"],
        stdout=subprocess.PIPE, text=True,
    ) as monitor, log.open("w", buffering=1) as output:
        for line in monitor.stdout:
            message = json.loads(line)
            if message["member"] == "NotifyPointerAxis":
                _, options, x, y = message["payload"]["data"]
                finish = options.get("finish", {}).get("data", False)
                output.write(json.dumps({"x": x, "y": y, "finish": finish}) + "\n")
        raise RuntimeError(f"Portal monitor exited with status {monitor.wait()}")


if __name__ == "__main__":
    operation, path = sys.argv[1:]
    {"approve": approve, "observe": observe}[operation](Path(path))
