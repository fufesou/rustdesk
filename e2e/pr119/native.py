import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


TEST_TIMEOUT = 60
SUITE_FILTERS = {
    "linux": ["ipc::", "uinput::", "terminal_service::"],
    "darwin": ["ipc::"],
    "win32": ["ipc::", "terminal_pipes_verify_the_client_process", "windows_cm_listener_tests::"],
}
PR_TESTS = {
    "linux": [
        "ipc::unix_credentials::e2e_peer_tests::main_checks_kernel_uid_on_private_connection",
        "ipc::unix_credentials::e2e_peer_tests::uinput_checks_kernel_uid_on_private_connection",
        "ipc::unix_credentials::tests::main_and_uinput_accept_unlinked_executable",
        "ipc::unix_credentials::tests::scoped_server_uids",
        "ipc::unix_credentials::tests::service_sync_requires_main_listener_owner",
    ],
    "darwin": [
        "ipc::unix_credentials::e2e_peer_tests::main_checks_kernel_uid_on_private_connection",
        "ipc::unix_credentials::tests::scoped_server_uids",
    ],
    "win32": [
        "ipc::ipc_auth::tests::windows_main_peer_requires_the_expected_account",
        "ipc::ipc_windows::tests::windows_cm_accepts_the_expected_user_and_session",
        "server::terminal_helper::tests::terminal_pipes_verify_the_client_process",
    ],
}


def build_test_binary(frontend, build_output):
    command = ["cargo", "test", "--locked", "--lib", "--no-run", "--message-format=json"]
    if frontend == "flutter":
        command.extend(["--features", "flutter"])
    with build_output.open("w", encoding="utf-8") as log:
        subprocess.run(command, stdout=log, check=True)
    for line in build_output.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if (
            event.get("reason") == "compiler-artifact"
            and event["target"]["name"] == "librustdesk"
            and event["profile"]["test"]
            and event["executable"]
        ):
            return Path(event["executable"]).resolve(strict=True)
    raise RuntimeError("Cargo did not build the RustDesk library test executable")


def platform_tests(frontend):
    expected = list(PR_TESTS[sys.platform])
    if sys.platform == "win32":
        module = "flutter" if frontend == "flutter" else "ui"
        expected.append(f"{module}::windows_cm_listener_tests::windows_cm_rejects_a_different_client_executable")
    return expected


def run_tests(executable, result, required):
    with result.open("w", encoding="utf-8") as log:
        status = subprocess.run(
            [str(executable), *SUITE_FILTERS[sys.platform]],
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=TEST_TIMEOUT,
            check=False,
        )
    output = result.read_text(encoding="utf-8", errors="replace")
    print(output)
    passed = {
        line.removeprefix("test ").removesuffix(" ... ok")
        for line in output.splitlines()
        if line.startswith("test ") and line.endswith(" ... ok")
    }
    missing = set(required) - passed
    if status.returncode != 0 or not passed or missing:
        raise RuntimeError(f"Native IPC tests failed or did not run. Missing passes: {sorted(missing)}")


def main():
    out = Path(os.environ["RUNNER_TEMP"]) / "pr119-evidence"
    frontend = os.environ["RD_FRONTEND"]
    pr = os.environ["RD_VARIANT"] == "pr"
    if pr and sys.platform in {"linux", "darwin"}:
        # Register the fixture in the disposable source checkout so it can call the real guards.
        with Path("src/ipc/unix_credentials.rs").open("a", encoding="utf-8") as source:
            source.write(
                '\n#[cfg(test)]\n#[path = "../../../e2e/pr119/unix_peer_tests.rs"]\n'
                'mod e2e_peer_tests;\n'
            )
    executable = build_test_binary(frontend, out.parent / "pr119-cargo.jsonl")
    with executable.open("rb") as artifact:
        digest = hashlib.file_digest(artifact, "sha256").hexdigest()
    with (out / "provenance.txt").open("a", encoding="utf-8") as log:
        log.write(f"Native test executable SHA-256: {digest}\n")
    required = platform_tests(frontend) if pr else []
    run_tests(executable, out / "native.txt", required)


if __name__ == "__main__":
    main()
