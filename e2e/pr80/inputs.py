"""Resolve and record reproducible application and bridge inputs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


SOURCES = {
    "pr": "89c3bb754d468a2a48c59ae9b1022f360bcbe895",
    "master": "085b7a10a404a6b87d99735b7399f474f4e1bf93",
    "1.4.9": "6c578292e8ebbbec708b76986ba8c4bc7c509747",
}
RELEASE = "rustdesk-1.4.9-x86_64.deb"
RELEASE_SHA256 = "7244ba47c40e804172044bfbe659467c54ce46554c98e78c8c0406f1d612fda3"
BRIDGE_FILES = ("src/bridge_generated.rs", "src/bridge_generated.io.rs",
                "flutter/lib/generated_bridge.dart", "flutter/lib/generated_bridge.freezed.dart")
BRIDGE_NAME = "bridge-artifact"
BRIDGE_SDK = "3.22.3"
BUILD_SDK = "3.24.5"
WAIT_SECONDS = 10 * 60
POLL_SECONDS = 30
API_TIMEOUT = 60
DOWNLOAD_TIMEOUT = 300


def command(*args, timeout=API_TIMEOUT):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def github(path):
    return json.loads(command("gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"))


def find_build(source):
    path = f"actions/workflows/flutter-ci.yml/runs?head_sha={source}&per_page=20"
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        runs = [run for run in github(path)["workflow_runs"] if run["head_sha"] == source]
        for run in runs:
            items = github(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
            names = {item["name"] for item in items if not item["expired"]}
            debs = sorted(name for name in names if name.endswith("-x86_64.deb"))
            if BRIDGE_NAME in names and len(debs) == 1:
                return run, debs[0]
        if all(run["status"] == "completed" for run in runs) or time.monotonic() >= deadline:
            return None
        print(f"Waiting for pinned Linux build and bridge: {source}", flush=True)
        time.sleep(POLL_SECONDS)


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def package_file(directory):
    files = sorted(directory.glob("*.deb"))
    if len(files) != 1:
        raise ValueError(f"Expected one Linux .deb in {directory}, got {len(files)}")
    return files[0]


def write_manifest(directory, version, provenance):
    deb = package_file(directory)
    package, architecture, release = (command("dpkg-deb", "-f", deb, field)
                                      for field in ("Package", "Architecture", "Version"))
    if package != "rustdesk" or architecture != "amd64":
        raise ValueError(f"Unexpected package identity: {package} {architecture}")
    digest = sha256(deb)
    if version == "1.4.9" and (release != version or digest != RELEASE_SHA256):
        raise ValueError(f"Unexpected 1.4.9 package version or digest: {release}, {digest}")
    bridge = {} if version == "1.4.9" else {
        name: sha256(directory / "bridge" / name) for name in BRIDGE_FILES
    }
    manifest = {"version": version, "package_version": release, "source": SOURCES[version],
                "platform": "linux", "architecture": architecture, "ui": "flutter",
                "deb": deb.name, "sha256": digest, "bridge": bridge,
                "bridge_sdk": BRIDGE_SDK if bridge else None,
                "build_sdk": BUILD_SDK if bridge else None, **provenance}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Verified {version}: {release} {digest}")


def download_artifact(run_id, name, directory):
    command("gh", "run", "download", str(run_id), "-R", os.environ["GITHUB_REPOSITORY"],
            "-n", name, "-D", directory, timeout=DOWNLOAD_TIMEOUT)


def download(version, directory):
    if version == "1.4.9":
        command("gh", "release", "download", version, "-R", "rustdesk/rustdesk", "-p", RELEASE,
                "-D", directory, timeout=DOWNLOAD_TIMEOUT)
        write_manifest(directory, version, {"release_asset": RELEASE})
        return True
    selected = find_build(SOURCES[version])
    if selected is None:
        print(f"No matching .deb and bridge for {version}; build the pinned source in this run")
        return False
    run, name = selected
    download_artifact(run["id"], name, directory)
    download_artifact(run["id"], BRIDGE_NAME, directory / "bridge")
    write_manifest(directory, version, {"run_id": run["id"], "build_url": run["html_url"],
                                        "artifact": name})
    return True


def peer_input(directory, version):
    folder = directory / f"peer-{version}"
    if not (folder / "manifest.json").is_file():
        raise FileNotFoundError(f"No verified Linux package for {version} at {SOURCES[version]}")
    manifest = json.loads((folder / "manifest.json").read_text())
    deb = package_file(folder)
    if manifest["source"] != SOURCES[version] or deb.name != manifest["deb"]:
        raise ValueError(f"Package identity for {version} does not match the pinned input")
    if sha256(deb) != manifest["sha256"]:
        raise ValueError(f"Package digest mismatch for {version}")
    bridge = manifest.get("bridge")
    expected = set() if version == "1.4.9" else set(BRIDGE_FILES)
    if not isinstance(bridge, dict) or bridge.keys() != expected:
        raise ValueError(f"Bridge manifest for {version} does not list the expected files")
    for name, digest in bridge.items():
        if sha256(folder / "bridge" / name) != digest:
            raise ValueError(f"Bridge digest mismatch for {version}: {name}")
    return deb, manifest


def main(action, version, directory):
    directory.mkdir(parents=True, exist_ok=True)
    if action == "fetch":
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"source={SOURCES[version]}", file=output)
        found = download(version, directory)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"found={str(found).lower()}\n")
    elif action == "built":
        if command("git", "-C", "app", "rev-parse", "HEAD") != SOURCES[version]:
            raise ValueError(f"Fallback build checkout must match {SOURCES[version]}")
        write_manifest(directory, version, {"run_id": int(os.environ["GITHUB_RUN_ID"]),
                                            "artifact": f"peer-{version}", "fallback_build": True})
    else:
        raise ValueError(f"Unknown input action: {action}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
