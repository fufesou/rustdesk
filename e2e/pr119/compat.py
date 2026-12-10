import argparse
import re
import secrets
import subprocess
import time
from contextlib import ExitStack


MARKER = "ipccompat"
WINDOW = "IPC compatibility editor"
BINARY = "/usr/share/rustdesk/rustdesk"
PORT = 21118


def docker(*args, capture=False, check=True, **kwargs):
    return subprocess.run(
        ["docker", *args], text=True, check=check, capture_output=capture, timeout=25, **kwargs
    )


def in_desktop(name, *args, capture=False, check=True):
    return docker("exec", name, *args, capture=capture, check=check)


def wait_for(description, probe, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {description}")


def start_desktop(stack, network, role, image):
    name = f"{network}-{role}"
    docker(
        "run", "--detach", "--network", network, "--name", name,
        "--shm-size", "512m", image, capture=True,
    )
    stack.callback(docker, "rm", "--force", name, capture=True)
    docker("exec", "--detach", name, "Xvfb", ":99", "-screen", "0", "1024x768x24", "-nolisten", "tcp")
    wait_for(f"{role} X display", lambda: in_desktop(name, "xdotool", "getdisplaygeometry", capture=True, check=False).returncode == 0)
    dock_script = 'dbus-launch --sh-syntax > "$HOME/.session"; . "$HOME/.session"; export DBUS_SESSION_BUS_ADDRESS; exec openbox'
    docker("exec", "--detach", name, "sh", "-ec", dock_script)
    wait_for(f"{role} desktop session", lambda: in_desktop(name, "test", "-s", "/home/fixture/.session", check=False).returncode == 0)
    return name


def launch(name, *args):
    docker(
        "exec", "--detach", name, "sh", "-ec",
        '. "$HOME/.session"; export DBUS_SESSION_BUS_ADDRESS; exec "$@" >/tmp/rustdesk.out 2>&1',
        "sh", *args,
    )


def write_profile(receiver, password):
    script = """from pathlib import Path
import sys

profile = Path.home() / ".config" / "rustdesk"
profile.mkdir(parents=True, exist_ok=True)
(profile / "RustDesk.toml").write_text(f'id = "73100421"\\npassword = "{sys.stdin.read()}"\\n')
(profile / "RustDesk2.toml").write_text(
    '[options]\\ndirect-server = "Y"\\ncustom-rendezvous-server = "127.0.0.1"\\n'
    'approve-mode = "password"\\nverification-method = "use-permanent-password"\\n'
)
"""
    docker("exec", "--interactive", receiver, "python3", "-c", script, input=password)


def test_pair(controller_version, receiver_version, images):
    network = f"rd-pr119-{secrets.token_hex(5)}"
    password = secrets.token_hex(12)
    with ExitStack() as stack:
        docker("network", "create", "--internal", network, capture=True)
        stack.callback(docker, "network", "rm", network, capture=True)
        receiver = start_desktop(stack, network, "receiver", images[receiver_version])
        controller = start_desktop(stack, network, "controller", images[controller_version])
        write_profile(receiver, password)
        editor = 'IFS= read -r line; printf "%s\\n" "$line" > /tmp/received; sleep 60'
        docker("exec", "--detach", receiver, "xterm", "-T", WINDOW, "-e", "sh", "-ec", editor)
        wait_for("receiver editor focus", lambda: in_desktop(
            receiver, "xdotool", "search", "--onlyvisible", "--name", WINDOW, "windowactivate", "--sync",
            capture=True, check=False,
        ).returncode == 0)
        launch(receiver, BINARY, "--server")
        wait_for("receiver direct listener", lambda: f":{PORT}" in in_desktop(
            receiver, "ss", "-ltn", capture=True,
        ).stdout)
        address = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", receiver, capture=True).stdout.strip()
        launch(controller, BINARY, "--connect", address, "--password", password)

        wait_for("controller remote window", lambda: in_desktop(
            controller, "xdotool", "search", "--onlyvisible", "--name", re.escape(address), "windowactivate", "--sync",
            capture=True, check=False,
        ).returncode == 0)

        def delivered():
            result = in_desktop(receiver, "cat", "/tmp/received", capture=True, check=False)
            if result.returncode == 0:
                if result.stdout.rstrip("\n") != MARKER:
                    raise RuntimeError("Remote input differed from the expected marker")
                return True
            in_desktop(controller, "xdotool", "key", "--clearmodifiers", "ctrl+u")
            in_desktop(controller, "xdotool", "type", "--clearmodifiers", MARKER)
            in_desktop(controller, "xdotool", "key", "--clearmodifiers", "Return")
            return False

        wait_for("exact text in the controlled desktop", delivered)
    print(f"PASS: {controller_version} controlled {receiver_version} and the editor received the test marker", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pr_image")
    parser.add_argument("release_image")
    args = parser.parse_args()
    images = {"pr": args.pr_image, "1.5.5": args.release_image}
    failures = []
    for controller, receiver in [("pr", "1.5.5"), ("1.5.5", "pr")]:
        try:
            test_pair(controller, receiver, images)
        except (RuntimeError, subprocess.SubprocessError) as error:
            # A process command can contain the temporary fixture password.
            details = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            failures.append(f"{controller} to {receiver}: {details}")
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
