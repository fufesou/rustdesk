"""Find the fork CI artifacts for this PR and verify the source used by each producer."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = os.environ["GITHUB_REPOSITORY"]
API = f"repos/{REPO}"
ANDROID = "librustdesk.so.x86_64-linux-android"
BRIDGE = "bridge-artifact"
CI_WAIT_SECONDS = 90 * 60
POLL_SECONDS = 30
CHECKOUT_COMMAND = re.compile(r'\[command\].*[/\\]git(?:\.exe)?"? log -1 --format=%H\s*$')
CHECKOUT_SHA = re.compile(r"^\S+\s+([0-9a-f]{40})\s*$")
TRACKING_BASE = "e2e/pr17508-clipboard"
SOURCE_BRANCH = "fix/clipboard-clear-sync"
PRODUCERS = ("build rustdesk android apk x86_64-linux-android",
             "build rustdesk linux x86_64-unknown-linux-gnu")
DESKTOP_INPUTS = {
    "Windows": ("clipboard-windows-x86_64", "x86_64-pc-windows-msvc"),
    "macOS": ("clipboard-macos-aarch64", "aarch64-apple-darwin"),
}
WORKFLOWS = {
    ".github/workflows/flutter-build.yml",
    ".github/workflows/pr17508-clipboard.yml",
    ".github/workflows/pr17508-clipboard-tests.yml",
    ".github/workflows/pr17508-native-session.yml",
    ".github/workflows/pr17508-windows-files.yml",
}


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", f"{API}/{path}"]))


def tracking_runs(head):
    runs = api(f"actions/workflows/flutter-ci.yml/runs?head_sha={head}&event=pull_request&per_page=25")
    return [run for run in runs["workflow_runs"]
            if run["head_sha"] == head and run["head_branch"] == SOURCE_BRANCH
            and any(pr["base"]["ref"] == TRACKING_BASE for pr in run["pull_requests"])]


def completed_producers(run):
    jobs = api(f"actions/runs/{run}/jobs?per_page=100")["jobs"]
    producers = [job for job in jobs if job["name"].endswith(PRODUCERS)]
    if len(producers) == len(PRODUCERS) and all(job["status"] == "completed" for job in producers):
        return producers
    return []


def find_inputs(head):
    deadline = time.monotonic() + CI_WAIT_SECONDS
    while time.monotonic() < deadline:
        runs = tracking_runs(head)
        for run in runs:
            items = api(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
            names = {a["name"] for a in items if not a["expired"]}
            debs = [n for n in names if n.endswith("-x86_64.deb")]
            if {ANDROID, BRIDGE} <= names and len(debs) == 1:
                jobs = completed_producers(run["id"])
                if jobs:
                    return run["id"], debs[0], jobs
        if runs and all(run["status"] == "completed" for run in runs):
            raise RuntimeError(f"Tracking CI run {runs[0]['id']} has no complete set of unexpired peer artifacts")
        print(f"Waiting for CI artifacts for {head}", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"No available CI artifacts for {head}")


def checkout_revision(lines):
    after_log = False
    for raw in lines:
        line = raw.decode(errors="replace")
        if after_log and (match := CHECKOUT_SHA.fullmatch(line)):
            return match.group(1)
        after_log = bool(CHECKOUT_COMMAND.search(line))
    return None


def checkout_commit(job_id):
    command = ["gh", "api", "--allow-escape-sequences", f"{API}/actions/jobs/{job_id}/logs"]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            revision = checkout_revision(process.stdout)
            if revision is not None:
                return revision
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.terminate()
    raise RuntimeError(f"Missing checkout revision in CI job {job_id}")


def only_harness_changes(head, revision):
    comparison = api(f"compare/{head}...{revision}")
    files = comparison["files"]
    paths = {file["filename"] for file in files}
    paths.update(file["previous_filename"] for file in files if "previous_filename" in file)
    return (comparison["status"] == "ahead" and 0 < len(files) < 300
            and all(path in WORKFLOWS or path.startswith("e2e/pr17508/") for path in paths))


def verify_jobs(jobs, head, expected_tree):
    revisions = {}
    for job in jobs:
        revision = checkout_commit(job["id"])
        actual_tree = api(f"git/commits/{revision}")["tree"]["sha"]
        if actual_tree != expected_tree and not only_harness_changes(head, revision):
            raise RuntimeError(f"CI job {job['id']} tree {actual_tree} differs from PR tree {expected_tree}")
        revisions[job["name"]] = revision
    return revisions


def desktop_manifest(head, platform):
    name, producer = DESKTOP_INPUTS[platform]
    tree = api(f"git/commits/{head}")["tree"]["sha"]
    deadline = time.monotonic() + CI_WAIT_SECONDS
    while time.monotonic() < deadline:
        runs = tracking_runs(head)
        for run in runs:
            run_id = run["id"]
            items = api(f"actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
            if not any(item["name"] == name and not item["expired"] for item in items):
                continue
            jobs = api(f"actions/runs/{run_id}/jobs?per_page=100")["jobs"]
            revisions = verify_jobs([job for job in jobs if job["name"].endswith(producer)], head, tree)
            if len(revisions) != 1:
                raise RuntimeError(f"CI run {run_id} did not identify one {platform} producer")
            return {"source": head, "producer": run_id, "producer_checkouts": revisions, "artifact": name}
        if runs and all(run["status"] == "completed" for run in runs):
            raise RuntimeError(f"Tracking CI run {runs[0]['id']} did not produce {name}")
        print(f"Waiting for {platform} test bundle for {head}", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"No {platform} test bundle for {head}")


def desktop_outputs(platforms):
    source = os.environ["SOURCE"]
    for platform in platforms:
        manifest = desktop_manifest(source, platform)
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"{platform.lower()}={manifest['producer']}\n")
        print(json.dumps(manifest), flush=True)


def reusable_packages():
    head = os.environ["SOURCE"]
    items = api("actions/artifacts?name=clipboard-peers&per_page=100")["artifacts"]
    for item in items:
        producer = item["workflow_run"]
        if item["expired"] or producer["head_sha"] != head or producer["head_branch"] != SOURCE_BRANCH:
            continue
        run = api(f"actions/runs/{producer['id']}")
        if (run["head_repository"]["full_name"] == REPO and run["event"] == "pull_request"
                and run["path"] == ".github/workflows/pr17508-clipboard.yml"
                and any(pr["base"]["ref"] == TRACKING_BASE for pr in run["pull_requests"])):
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                out.write(f"run={run['id']}\n")
            print(f"Using the existing package run {run['id']} for {head}", flush=True)
            return
    print(f"No matching package artifact for {head}. Packaging the selected revision.", flush=True)


def main():
    head, tree = subprocess.check_output(
        ["git", "-C", "app", "show", "-s", "--format=%H %T", "HEAD"], text=True).split()
    run, deb, jobs = find_inputs(head)
    revisions = verify_jobs(jobs, head, tree)
    out = Path("packages")
    out.mkdir()
    for name, dest in [(deb, out), (ANDROID, Path(os.environ["RUNNER_TEMP"]) / "native"), (BRIDGE, Path("app"))]:
        subprocess.run(["gh", "run", "download", str(run), "-R", REPO, "-n", name, "-D", str(dest)], check=True)
    manifest = {"source": head, "tree": tree, "producer": run, "producer_checkouts": revisions}
    (out / "source.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest), flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--desktop":
        desktop_outputs(sys.argv[2:] or DESKTOP_INPUTS)
    elif sys.argv[1:] == ["--reuse-packages"]:
        reusable_packages()
    else:
        main()
