"""Configuration and assertions shared by the two peers on the hosted runner."""
import base64
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

TEMP = Path(os.environ["RUNNER_TEMP"])
APP = "com.carriez.flutter_hbb"
HELPER = "org.rustdesk.qa.clipboard"
PORT = 21118
FORWARD = 21119
PHONE_CONTROLLER_TARGET = "10.0.2.2"
DESKTOP_CONTROLLER_TARGET = f"127.0.0.1:{FORWARD}"
PASSWORD = secrets.token_hex(16)
RESULTS = []


def cmd(args, *, data=None, timeout=30, env=None):
    process = subprocess.run(args, input=data, capture_output=True, text=True, timeout=timeout, env=env)
    if process.returncode:
        error = process.stderr.strip().replace(PASSWORD, "<redacted>")[-360:]
        raise RuntimeError(f"{Path(args[0]).name} exited {process.returncode}: {error}")
    return process.stdout.strip()


def wait_for(description, observable, seconds=25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if observable():
            return
        time.sleep(0.35)
    raise AssertionError(description)


def record(description):
    RESULTS.append(description)
    print(f"PASS {description}", flush=True)


def peer_profile(cleanup, *, platform, sync=True, view=False):
    settings = [f"disable_clipboard = {str(not sync).lower()}", f"view_only = {str(view).lower()}", "[options]"]
    if cleanup is not None:
        settings.append("clear-clipboard-on-disconnect = '" + ("Y" if cleanup else "N") + "'")
    # RustDesk removes saved peers that have no platform in their connection history.
    settings.extend(["[info]", f"platform = '{platform}'"])
    return "\n".join(settings) + "\n"


def peer_name(target):
    if ":" in target:
        target = "base64_" + base64.b64encode(target.encode()).decode()
    return target + ".toml"


def host_configs():
    return {
        "RustDesk.toml": f"password = '{PASSWORD}'\n",
        "RustDesk2.toml": "[options]\ndirect-server = 'Y'\ncustom-rendezvous-server = '127.0.0.1'\n"
                         "enable-lan-discovery = 'N'\napprove-mode = 'password'\n"
                         "verification-method = 'use-permanent-password'\nenable-clipboard = 'Y'\n",
        "RustDesk_local.toml": "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n",
    }


def summary():
    path = TEMP / "clipboard-results.json"
    path.write_text(json.dumps({"passed": RESULTS}, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write("### Clipboard assertions\n\n")
        for item in RESULTS:
            out.write(f"- {item}\n")
