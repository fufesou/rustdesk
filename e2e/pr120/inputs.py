"""Resolve verified Linux inputs for PR 120 from the pinned Full Flutter CI runs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

REPO = "fufesou/rustdesk"
BUILDS = {
    "base": (48776748185, "8a9417231c921530d75dc7426c44077c27629ced", "1.5.5"),
    "pr": (48958447263, "967bb0863e5da2509cf0185c17197db000047681", "1.5.5"),
    "old": (48580281343, "244a2dc3e66453747902824b618f5a73dfd17d80", "1.5.4"),
}
BUILD_WAIT = 60 * 60
POLL_SECONDS = 30
DOWNLOAD_TIMEOUT = 180
TEMP = Path(os.environ["RUNNER_TEMP"])


def api(path):
    result = subprocess.check_output(
        ["gh", "api", f"repos/{REPO}/actions/{path}"], timeout=DOWNLOAD_TIMEOUT
    )
    return json.loads(result)


def artifact(role, name):
    run_id, source, _ = BUILDS[role]
    deadline = time.monotonic() + BUILD_WAIT
    while time.monotonic() < deadline:
        run = api(f"runs/{run_id}")
        if run["head_sha"] != source or run["path"] != ".github/workflows/flutter-ci.yml":
            raise RuntimeError(f"Unexpected source for {role} run {run_id}")
        items = api(f"runs/{run_id}/artifacts?per_page=100")["artifacts"]
        matches = [a for a in items if a["name"] == name and not a["expired"]]
        if matches:
            item, = matches
            if item["workflow_run"]["head_sha"] != source:
                raise RuntimeError(f"Unexpected artifact source for {name}")
            return item
        if run["status"] == "completed":
            raise RuntimeError(f"Missing {name} in {run['html_url']}")
        print(f"Waiting for {name} from {run_id}", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"{run_id} did not provide {name}")


def fetch(role, kind, dest):
    run_id, sha, version = BUILDS[role]
    name = f"rustdesk-{version}-x86_64.deb" if kind == "deb" else "bridge-artifact"
    item = artifact(role, name)
    archive = TEMP / f"{role}-{kind}.zip"
    endpoint = f"repos/{REPO}/actions/artifacts/{item['id']}/zip"
    with archive.open("xb") as output:
        subprocess.run(["gh", "api", endpoint], stdout=output, timeout=DOWNLOAD_TIMEOUT, check=True)
    with archive.open("rb") as src:
        digest = "sha256:" + hashlib.file_digest(src, "sha256").hexdigest()
    if digest != item["digest"]:
        raise RuntimeError(f"Digest mismatch for {name}")
    with zipfile.ZipFile(archive) as bundle:
        if kind == "deb":
            bundle.extract(name, dest)
        else:
            bundle.extractall(dest)
    evidence = dict(role=role, source=sha, run=run_id, name=name, digest=digest, artifact=item["id"])
    (TEMP / "evidence" / f"{role}-{kind}.json").write_text(json.dumps(evidence, indent=2))
    print(json.dumps(evidence), flush=True)


def prepare(controller, host):
    packages = {host} if controller == "probe" else {host, controller}
    for role in sorted(packages):
        fetch(role, "deb", TEMP / role)
    if controller != "probe":
        sha = subprocess.check_output(["git", "-C", "app", "rev-parse", "HEAD"], text=True).strip()
        if sha != BUILDS[controller][1]:
            raise RuntimeError("Wrong controller checkout")
        fetch(controller, "bridge", Path("app"))
        (TEMP / "pr118-controller-deb").symlink_to(TEMP / controller)
        (TEMP / "pr118-host-deb").symlink_to(TEMP / host)


if __name__ == "__main__":
    if sys.argv[1] == "sha":
        print(BUILDS[sys.argv[2]][1])
    else:
        prepare(sys.argv[1], sys.argv[2])
