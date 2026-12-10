"""Run one required shard and keep a result for each of its case IDs."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import tempfile
import traceback

from inputs import peer_input
from matrix import first_phase


RUNNER_TEMPORARY = Path("/var/tmp")
COMMAND_TIMEOUT = 60
RESULTS_NAME = "results.json"
BINARY_PATH = "usr/share/rustdesk/rustdesk"


def write_results(directory, results):
    path = directory / RESULTS_NAME
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(results, indent=2) + "\n")
    pending.replace(path)


def unpack(directory, version, packages):
    deb, manifest = peer_input(packages, version)
    tree = directory / f"rustdesk-{version}"
    subprocess.run(["dpkg-deb", "-x", deb, tree], check=True, timeout=COMMAND_TIMEOUT)
    binary = tree / BINARY_PATH
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise FileNotFoundError(f"Package for {version} has no executable desktop bundle")
    return binary, manifest


def run_case(case, *, environment, evidence, binaries):
    from desktop import Blocked, run
    from gui_cases import GuiRun

    with tempfile.TemporaryDirectory(dir=environment, prefix="session-") as directory:
        folder = Path(directory)
        folder.chmod(0o755)
        try:
            outcome = GuiRun(case, directory=folder, binaries=binaries, evidence=evidence).run()
        except Blocked as error:
            return {"status": "blocked", "reason": str(error)}
        except subprocess.CalledProcessError as error:
            return {"status": "failed", "reason": f"{Path(error.cmd[0]).name} exited {error.returncode}"}
        except (TimeoutError, subprocess.TimeoutExpired) as error:
            return {"status": "failed", "reason": f"Timed out ({type(error).__name__})"}
        except (AssertionError, ConnectionError, FileNotFoundError, ValueError) as error:
            return {"status": "failed", "reason": str(error)}
        finally:
            run("sudo", "-n", "chown", "-R", f"{os.getuid()}:{os.getgid()}", folder)
    return {"status": "passed", "assertions": outcome}


def inventory(directory, packages, cases):
    peers, errors = {}, {}
    versions = {version for case in cases for version in (case.controller, case.host)}
    for version in sorted(versions):
        try:
            peers[version] = unpack(directory, version, packages)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors[version] = f"Cannot use {version} package ({type(error).__name__}): {error}"
    return peers, errors


def describe(case, peers):
    return {**asdict(case), "runner_image": os.environ.get("ImageOS"),
            "runner_image_version": os.environ.get("ImageVersion"), "endpoint_type": "virtual-x11",
            "test_commit": os.environ.get("GITHUB_SHA"),
            "packages": {version: peers[version][1] for version in {case.controller, case.host} if version in peers}}


def setup():
    if os.environ.get("PR80_SETUP") != "success":
        return "Runner dependencies or protocol generation failed; see the runtime step"
    try:
        from desktop import reserve_users
        import gui_cases  # noqa: F401
        reserve_users()
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        return f"Cannot initialize the isolated runner ({type(error).__name__}): {error}"
    return None


def run_suite(cases, directory, *, packages, evidence):
    peers, unavailable = inventory(directory, packages, cases)
    setup_error = setup()
    results = []
    for case in cases:
        base = describe(case, peers)
        reasons = [unavailable[version] for version in sorted({case.controller, case.host}) if version in unavailable]
        if setup_error:
            reasons.append(setup_error)
        if reasons:
            outcome = {"status": "blocked", "reason": " | ".join(reasons)}
        else:
            case_evidence = evidence / case.id
            case_evidence.mkdir(exist_ok=True)
            try:
                outcome = run_case(case, environment=directory, evidence=case_evidence,
                                   binaries={version: value[0] for version, value in peers.items()})
            except Exception as error:
                frames = traceback.extract_tb(error.__traceback__)
                where = " → ".join(f"{Path(item.filename).name}:{item.lineno}" for item in frames)
                outcome = {"status": "failed", "reason": f"{type(error).__name__} at {where}"}
        print(f"{case.id} {outcome['status']} {outcome.get('reason', '')}", flush=True)
        results.append({**base, **outcome})
        write_results(evidence, results)
    return int(any(item["status"] != "passed" for item in results))


def main():
    evidence = Path(os.environ["PR80_EVIDENCE"])
    packages = Path(os.environ["PR80_PACKAGES"])
    suite = os.environ["PR80_SUITE"]
    cases = [case for case in first_phase() if case.suite == suite]
    if not cases:
        raise ValueError(f"No cases are defined for shard {suite}")
    evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RUNNER_TEMPORARY, prefix="pr80-") as directory:
        path = Path(directory)
        path.chmod(0o755)
        return run_suite(cases, path, packages=packages, evidence=evidence)


if __name__ == "__main__":
    raise SystemExit(main())
