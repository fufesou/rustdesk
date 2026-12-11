"""Fetch artifacts from an exact Full Flutter CI dispatch."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = os.environ.get("GITHUB_REPOSITORY", "fufesou/rustdesk")
BUILDS = json.loads(Path(__file__).with_name("builds.json").read_text())
BUILD_WAIT_SECONDS = 90 * 60
POLL_SECONDS = 30
COMMAND_TIMEOUT = 60
ARTIFACTS = {
    "bridge": "bridge-artifact",
    "bridge-macos-arm": "bridge-artifact-flutter-3.44",
    "android": "librustdesk.so.x86_64-linux-android",
}


def api(path):
    output = subprocess.check_output(
        ["gh", "api", f"repos/{REPO}/{path}"], timeout=COMMAND_TIMEOUT
    )
    return json.loads(output)


def matching_build(run_id, ref, sha, artifact):
    deadline = time.monotonic() + BUILD_WAIT_SECONDS
    while time.monotonic() < deadline:
        run = api(f"actions/runs/{run_id}")
        if (run["head_sha"], run["head_branch"], run["event"]) != (sha, ref, "workflow_dispatch"):
            raise RuntimeError(f"Run {run_id} is not the dispatch of {ref} at {sha}")
        if run["path"].split("@", 1)[0] != ".github/workflows/flutter-ci.yml":
            raise RuntimeError(f"Run {run_id} did not use the Full Flutter CI workflow")
        items = api(f"actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
        if any(item["name"] == artifact and not item["expired"] for item in items):
            return run
        if run["status"] == "completed":
            raise RuntimeError(f"{ref} at {sha}: {artifact} missing from run {run_id}")
        print(f"Waiting for {artifact} from {ref} at {sha} (run {run_id})", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"No {artifact} from {ref} at {sha} (run {run_id})")


def download(role, kind, dest):
    source = BUILDS[role]
    ref, sha, version = source["ref"], source["sha"], source["version"]
    artifact = f"rustdesk-{version}-x86_64.deb" if kind == "deb" else ARTIFACTS[kind]
    run = matching_build(source["run"], ref, sha, artifact)
    subprocess.run(
        ["gh", "run", "download", str(run["id"]), "-R", REPO, "-n", artifact, "-D", dest],
        check=True,
        timeout=COMMAND_TIMEOUT,
    )
    manifest = {"role": role, "source": sha, "ref": ref, "run": run["id"], "artifact": artifact}
    if kind == "deb":
        with (Path(dest) / artifact).open("rb") as package:
            manifest["sha256"] = hashlib.file_digest(package, "sha256").hexdigest()
    evidence = Path(os.environ["PR118_EVIDENCE"])
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"input-{role}-{kind}.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "sha":
        print(BUILDS[sys.argv[2]]["sha"])
    else:
        download(*sys.argv[1:])
