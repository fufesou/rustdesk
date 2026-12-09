"""Coordinate an authenticated clipboard test between two native desktop runners."""
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from common import PASSWORD, TEMP, host_configs, peer_name, peer_profile, record, summary, wait_for
from native_board import app_binary, clipboard
import windows_files

SESSION_TIMEOUT = 90
ARTIFACT_TIMEOUT = 600
ARTIFACT_POLL_SECONDS = 5
RETENTION_SECONDS = 3
WINDOWS_INSTALL_TIMEOUT = 240
FIXTURE = TEMP / "native-session"
PEER_ID = re.compile(r"[0-9]{6,16}")
PENDING_ARTIFACT_MESSAGES = (
    b"no artifacts found", b"no valid artifacts found", b"no artifact matches any of the names or patterns provided",
)
WINDOWS = sys.platform == "win32"
REMOTE_PLATFORM = "Mac OS" if WINDOWS else "Windows"
ARTIFACT = f"clipboard-{os.environ['PAIR_NAME']}"


def command(args, *, data=None, timeout=30):
    try:
        result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{Path(args[0]).name} did not finish in {timeout} seconds") from None
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed with exit status {result.returncode}")
    return result.stdout


def config_dir(*, service=False):
    if WINDOWS:
        base = Path(os.environ["APPDATA"])
        if service:
            base = Path(os.environ["WINDIR"]) / "ServiceProfiles/LocalService/AppData/Roaming"
        return base / "RustDesk/config"
    return Path.home() / "Library/Preferences/com.carriez.RustDesk"


def configure(*, service=False):
    files = host_configs()
    options = files["RustDesk2.toml"].replace("direct-server = 'Y'", "direct-server = 'N'")
    files["RustDesk2.toml"] = options.replace("custom-rendezvous-server = '127.0.0.1'\n", "")
    dest = config_dir(service=service)
    dest.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (dest / name).write_text(content, encoding="utf-8")


def fetch_artifact(name):
    args = ["gh", "run", "download", os.environ["GITHUB_RUN_ID"], "-R", os.environ["GITHUB_REPOSITORY"],
            "-n", ARTIFACT + "-" + name, "-D", str(FIXTURE)]
    deadline = time.monotonic() + ARTIFACT_TIMEOUT
    while time.monotonic() < deadline:
        result = subprocess.run(args, capture_output=True, timeout=60)
        if result.returncode == 0:
            return
        if not any(message in result.stderr for message in PENDING_ARTIFACT_MESSAGES):
            raise RuntimeError(f"Unable to download the {name} fixture")
        time.sleep(ARTIFACT_POLL_SECONDS)
    raise TimeoutError(f"The other runner did not upload {name}")


def wait_artifact(name):
    repo = os.environ["GITHUB_REPOSITORY"]
    run = os.environ["GITHUB_RUN_ID"]
    endpoint = f"repos/{repo}/actions/runs/{run}/artifacts?per_page=100"
    deadline = time.monotonic() + ARTIFACT_TIMEOUT
    while time.monotonic() < deadline:
        artifacts = json.loads(command(["gh", "api", endpoint]))["artifacts"]
        if any(item["name"] == name and not item["expired"] for item in artifacts):
            return
        time.sleep(ARTIFACT_POLL_SECONDS)
    raise TimeoutError(f"The other runner did not publish {name}")


def create_key():
    command(["openssl", "genpkey", "-algorithm", "RSA", "-out", FIXTURE / "secret.pem"])
    command(["openssl", "pkey", "-in", FIXTURE / "secret.pem", "-pubout", "-out", FIXTURE / "public.pem"])


def start_app(binary, *args):
    with (FIXTURE / "app.log").open("ab") as log:
        return subprocess.Popen([binary, *args], stdout=log, stderr=log, stdin=subprocess.DEVNULL)


def identity(binary):
    result = command([binary, "--get-id"]).decode().strip()
    if not PEER_ID.fullmatch(result):
        raise RuntimeError("The registered test host did not return a valid ID")
    return result


def registered(*, service=False):
    path = config_dir(service=service) / "RustDesk.toml"
    try:
        with path.open("rb") as file:
            return tomllib.load(file).get("key_confirmed") is True
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        return False


def install_windows_host(binary):
    configure(service=True)
    print("Installing the Windows host service", flush=True)
    with (FIXTURE / "install.log").open("wb") as log:
        subprocess.run([binary, "--silent-install", "printer=0"], stdin=subprocess.DEVNULL,
                       stdout=log, stderr=subprocess.STDOUT, timeout=WINDOWS_INSTALL_TIMEOUT, check=True)
    service = "if ((Get-Service RustDesk).Status -ne 'Running') { throw 'RustDesk service is not running' }"
    command(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + service])
    installed = Path(os.environ["ProgramFiles"]) / "RustDesk/rustdesk.exe"
    if b"Done!" not in command([installed, "--password", PASSWORD]).splitlines():
        raise RuntimeError("The Windows host service did not accept its temporary password")
    return installed


def prepare_host(*, download_key=True):
    if download_key:
        fetch_artifact("key")
    configure()
    binary = app_binary()
    clipboard("clear")
    if WINDOWS:
        binary = install_windows_host(binary)
    else:
        start_app(binary, "--server")
    print("Waiting for host registration", flush=True)
    wait_for("The test host did not register on the public rendezvous server",
             lambda: registered(service=WINDOWS), SESSION_TIMEOUT)
    data = json.dumps({"id": identity(binary), "password": PASSWORD}).encode()
    command(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", FIXTURE / "public.pem", "-pkeyopt",
             "rsa_padding_mode:oaep", "-out", FIXTURE / "peer.enc"], data=data)


def host_connection(prefix=ARTIFACT):
    directory = FIXTURE if prefix == ARTIFACT else FIXTURE / prefix
    data = command(["openssl", "pkeyutl", "-decrypt", "-inkey", FIXTURE / "secret.pem", "-in", directory / "peer.enc",
                    "-pkeyopt", "rsa_padding_mode:oaep"])
    peer = json.loads(data)
    if not PEER_ID.fullmatch(peer["id"]):
        raise ValueError("The encrypted connection fixture contains an invalid peer ID")
    return peer


def expect(value, message):
    wait_for(message, lambda: clipboard("read") == value, SESSION_TIMEOUT)


def host_clipboard():
    expect("RD-QA-controller-copy", "The host did not receive the controller's initial copy")
    clipboard("write", "RD-QA-host-ack")
    expect("", "The controller's live clear did not reach the host")
    clipboard("write", "RD-QA-clear-ack")
    expect("RD-QA-controller-recopy", "The next controller copy did not reach the host")
    record("Controller copy, clear, and recopy reached the native host clipboard")
    clipboard("write", "RD-QA-host-copy")
    expect("RD-QA-copy-ack", "The controller did not acknowledge the host copy")
    clipboard("clear")
    expect("RD-QA-host-clear-ack", "The controller did not acknowledge the host clear")
    clipboard("write", "RD-QA-host-final")
    expect("", "The opted-in disconnect did not clear the host clipboard")
    time.sleep(RETENTION_SECONDS)
    expect("", "The host clipboard did not stay empty after disconnect")
    record("The host clipboard was cleared after the opted-in disconnect")


def close_controller(process):
    if WINDOWS:
        script = f"if (!(Get-Process -Id {process.pid}).CloseMainWindow()) {{ throw 'No desktop session window' }}"
        command(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + script])
    else:
        script = (f'tell application "System Events" to tell (first process whose unix id is {process.pid}) '
                  'to click (first button of window 1 whose subrole is "AXCloseButton")')
        command(["osascript", "-e", script])
    wait_for("The native session window did not close", lambda: process.poll() is not None, SESSION_TIMEOUT)


def controller_clipboard(process):
    clipboard("write", "RD-QA-controller-copy")
    expect("RD-QA-host-ack", "The native controller did not receive the host acknowledgement")
    clipboard("clear")
    expect("RD-QA-clear-ack", "The host did not acknowledge the controller clear")
    clipboard("write", "RD-QA-controller-recopy")
    expect("RD-QA-host-copy", "The initial host copy did not reach the controller")
    clipboard("write", "RD-QA-copy-ack")
    expect("", "The host's live clear did not reach the native controller")
    clipboard("write", "RD-QA-host-clear-ack")
    expect("RD-QA-host-final", "The next host copy did not reach the controller")
    record("Host copy, clear, and recopy reached the native controller clipboard")
    close_controller(process)
    expect("RD-QA-host-final", "Disconnect changed the controller clipboard")
    record("The controller clipboard was retained after disconnect")


def run_controller():
    configure()
    fetch_artifact("peer")
    peer = host_connection()
    path = config_dir() / "peers" / peer_name(peer["id"])
    path.parent.mkdir(exist_ok=True)
    path.write_text(peer_profile(True, platform=REMOTE_PLATFORM), encoding="utf-8")
    clipboard("clear")
    process = start_app(app_binary(), "--connect", peer["id"], "--password", peer["password"], "--relay")
    try:
        controller_clipboard(process)
    finally:
        if process.poll() is None:
            process.terminate()
            wait_for("The disposable controller process did not stop", lambda: process.poll() is not None)


def check_session(action):
    try:
        action()
    finally:
        summary()


def windows_authentications():
    logs = config_dir().parent / "log/flutter_ffi"
    return sum(path.read_text(encoding="utf-8", errors="replace").count("handle_peer_info :")
               for path in logs.glob("*.log"))


def file_controller():
    configure()
    local = config_dir() / "RustDesk_local.toml"
    with local.open("a", encoding="utf-8") as options:
        options.write("enable-open-new-connections-in-tabs = 'N'\n")
    binary = app_binary()
    processes = []

    def connect(prefix):
        peer = host_connection(prefix)
        path = config_dir() / "peers" / peer_name(peer["id"])
        path.parent.mkdir(exist_ok=True)
        path.write_text(peer_profile(False, platform="Windows"), encoding="utf-8")
        previous = windows_authentications()
        process = start_app(binary, "--connect", peer["id"], "--password", peer["password"], "--relay")
        processes.append(process)
        wait_for("The Windows controller did not authenticate to the test host",
                 lambda: windows_authentications() > previous, SESSION_TIMEOUT)
        return process

    try:
        windows_files.controller(connect, close_controller)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=SESSION_TIMEOUT)


def file_source():
    windows_files.source()
    wait_artifact(windows_files.SOURCE + "-complete")


if __name__ == "__main__":
    FIXTURE.mkdir(mode=0o700, exist_ok=True)
    {
        "key": create_key,
        "prepare-host": prepare_host,
        "prepare-file-host": lambda: prepare_host(download_key=False),
        "wait-artifact": lambda: wait_artifact(sys.argv[2]),
        "host": lambda: check_session(host_clipboard),
        "controller": lambda: check_session(run_controller),
        "file-controller": lambda: check_session(file_controller),
        "file-source": lambda: check_session(file_source),
        "file-observer": lambda: check_session(windows_files.observer),
    }[sys.argv[1]]()
