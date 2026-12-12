"""Run one required shard and keep a result for each of its case IDs."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
import traceback

from inputs import peer_input
from matrix import first_phase, package_versions


RUNNER_TEMPORARY = Path("/var/tmp")
COMMAND_TIMEOUT = 60
RESULTS_NAME = "results.json"
BINARY_PATH = "usr/share/rustdesk/rustdesk"
DIAGNOSTIC_LINES = 30
SENSITIVE_LINE = re.compile(r"\b(password|credential|secret|token|keypair|private.key)\b", re.IGNORECASE)
EPHEMERAL_ID = re.compile(r"\b(?:\d{9,}|[a-f0-9]{24,}|[a-f0-9]{8}(?:-[a-f0-9]+){4})\b", re.IGNORECASE)
DIAGNOSTIC_LINE = re.compile(r"error|failed|warning|denied|cannot|not found", re.IGNORECASE)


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
        session = GuiRun(case, directory=folder, binaries=binaries, evidence=evidence)
        try:
            outcome = session.run()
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
            write_diagnostics(folder, evidence, session.password)
    return {"status": "passed", "assertions": outcome}


def write_diagnostics(folder, evidence, password):
    diagnostics = {}
    for path in folder.rglob("*.log"):
        if path.name.startswith(".") or "config" in path.relative_to(folder).parts:
            continue
        lines = path.read_text(errors="replace").splitlines()
        safe = [EPHEMERAL_ID.sub("<id>", line) for line in lines
                if password not in line and not SENSITIVE_LINE.search(line) and DIAGNOSTIC_LINE.search(line)]
        if safe:
            diagnostics[str(path.relative_to(folder))] = safe[-DIAGNOSTIC_LINES:]
    if diagnostics:
        (evidence / "diagnostics.json").write_text(json.dumps(diagnostics, indent=2) + "\n")
    configs = peer_settings(folder)
    if configs:
        (evidence / "peer-settings.json").write_text(json.dumps(configs, indent=2) + "\n")


def peer_settings(folder):
    fields = {"view_style": {"adaptive", "original", "custom"},
              "scroll_style": {"scrollbar", "scrollauto", "scrolledge"},
              "show_remote_cursor": {True, False}}
    configs = []
    for path in sorted(folder.glob("**/viewer/config/rustdesk/peers/*.toml")):
        try:
            config = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError:
            configs.append({"settings": "invalid TOML"})
            continue
        visible = {key: safe_setting(config.get(key), allowed) for key, allowed in fields.items()}
        visible["zoom-cursor"] = safe_setting(config.get("options", {}).get("zoom-cursor"), {"Y", ""})
        visible["custom_scale_percent"] = safe_setting(
            config.get("ui_flutter", {}).get("custom_scale_percent"), {"75", "150", "200"})
        visible["saved_session"] = bool(config.get("info", {}).get("hostname"))
        configs.append(visible)
    return configs


def safe_setting(value, allowed):
    if value is None:
        return None
    return value if isinstance(value, (bool, str)) and value in allowed else "unexpected"


def inventory(directory, packages, cases):
    peers, errors = {}, {}
    versions = {version for case in cases for version in package_versions(case.controller, case.host)}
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
            "packages": {version: peers[version][1] for version in package_versions(case.controller, case.host)
                         if version in peers}}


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
        reasons = [unavailable[version] for version in sorted(package_versions(case.controller, case.host))
                   if version in unavailable]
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
