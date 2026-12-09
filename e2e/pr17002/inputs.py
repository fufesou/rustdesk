"""Download peer artifacts built by Full Flutter CI from the exact source SHA."""

import json
import os
from pathlib import Path
import subprocess
import time


REPO = os.environ["GITHUB_REPOSITORY"]
TEMP = Path(os.environ["RUNNER_TEMP"])
BRANCH = "fix/ios-ime-input"
BRIDGE = "bridge-artifact"
ANDROID = "librustdesk.so.x86_64-linux-android"
BUILD_WAIT_SECONDS = 90 * 60
POLL_SECONDS = 30


def api(path):
    output = subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"], timeout=60)
    return json.loads(output)


def artifacts(source):
    deadline = time.monotonic() + BUILD_WAIT_SECONDS
    while time.monotonic() < deadline:
        data = api(f"actions/workflows/flutter-ci.yml/runs?branch={BRANCH}&head_sha={source}&event=workflow_dispatch")
        runs = [run for run in data["workflow_runs"] if run["head_sha"] == source]
        android_build, linux_package = find_peers(runs)
        if android_build and linux_package:
            return android_build, linux_package
        if runs and all(run["status"] == "completed" for run in runs):
            raise RuntimeError(f"Builds of {source} have no complete set of peer artifacts; latest: {runs[0]['html_url']}")
        print(f"Waiting for Full Flutter CI artifacts built from {source}", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"No usable Full Flutter CI build found for {BRANCH} at {source}")


def find_peers(runs):
    android = linux = None
    for run in runs:
        items = api(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        names = {item["name"] for item in items if not item["expired"]}
        debs = sorted(name for name in names if name.endswith("-x86_64.deb"))
        if android is None and {BRIDGE, ANDROID} <= names:
            android = run
        if linux is None and len(debs) == 1:
            linux = (run, debs[0])
        if android and linux:
            break
    return android, linux


def main():
    source = os.environ["SOURCE"]
    checkout = subprocess.check_output(["git", "-C", "app", "rev-parse", "HEAD"], text=True).strip()
    if checkout != source:
        raise RuntimeError(f"Expected {source}, checked out {checkout}")
    android, (linux, deb) = artifacts(source)
    downloads = [(linux, deb, TEMP / "desktop-deb"), (android, ANDROID, TEMP / "native"), (android, BRIDGE, "app")]
    for build, name, dest in downloads:
        subprocess.run(["gh", "run", "download", str(build["id"]), "-R", REPO, "-n", name, "-D", dest], check=True)
    evidence = TEMP / "ime-evidence"
    evidence.mkdir(exist_ok=True)
    manifest = {"source": source, "android_build": android["html_url"], "linux_build": linux["html_url"]}
    (evidence / "source.json").write_text(json.dumps(manifest, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"Source `{source}` · [Android build]({manifest['android_build']}) · [Linux build]({manifest['linux_build']})\n\n")


if __name__ == "__main__":
    main()
