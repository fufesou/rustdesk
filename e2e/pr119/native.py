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
        "ipc::unix_credentials::e2e_peer_tests::main_rejects_wrong_uid_before_sending",
        "ipc::unix_credentials::e2e_peer_tests::main_rejects_a_different_executable",
        "ipc::unix_credentials::e2e_peer_tests::uinput_rejects_non_root_before_sending",
        "ipc::unix_credentials::e2e_peer_tests::main_ipc_reports_an_active_terminal",
        "ipc::unix_credentials::tests::main_and_uinput_accept_unlinked_executable",
        "ipc::unix_credentials::tests::scoped_server_uids",
        "ipc::unix_credentials::tests::service_sync_requires_main_listener_owner",
    ],
    "darwin": [
        "ipc::unix_credentials::e2e_peer_tests::main_rejects_wrong_uid_before_sending",
        "ipc::unix_credentials::e2e_peer_tests::url_rejects_other_executable_before_sending",
        "ipc::unix_credentials::tests::scoped_server_uids",
    ],
    "win32": [
        "ipc::ipc_auth::tests::windows_main_peer_requires_the_expected_account",
        "ipc::ipc_windows::tests::windows_cm_accepts_the_expected_user_and_session",
        "ipc::ipc_windows::tests::windows_ipc_rejects_untrusted_server_before_sending",
        "ipc::ipc_windows::e2e_pipe_tests::cm_verifies_server_before_sending",
        "ipc::ipc_windows::e2e_pipe_tests::main_listener_enforces_the_expected_account",
        "ipc::ipc_windows::e2e_pipe_tests::cm_checks_the_protected_main_pipe_pid",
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


def insert_once(path, anchor, insertion, *, before=False):
    source = path.read_text(encoding="utf-8")
    replacement = insertion + anchor if before else anchor + insertion
    if source.count(anchor) != 1 or replacement in source:
        raise RuntimeError(f"Cannot register the private IPC fixture in {path}")
    path.write_text(source.replace(anchor, replacement), encoding="utf-8")


def register_unix_fixture():
    # These test-only overrides redirect connects in the disposable checkout.
    # The production UID, executable identity, and message checks still run.
    credentials = Path("src/ipc/unix_credentials.rs")
    with credentials.open("a", encoding="utf-8") as source:
        source.write(
            '\n#[cfg(test)]\n#[path = "../../../e2e/pr119/unix_peer_tests.rs"]\n'
            'pub(super) mod e2e_peer_tests;\n'
        )
    insert_once(
        Path("src/ipc.rs"),
        "async fn connect_with_path(ms_timeout: u64, path: &str) -> ResultType<ConnectionTmpl<ConnClient>> {\n",
        "    #[cfg(test)]\n"
        "    let private = unix_credentials::e2e_peer_tests::private_address();\n"
        "    #[cfg(test)]\n"
        "    let path = private.as_deref().unwrap_or(path);\n",
    )
    if sys.platform == "linux":
        insert_once(
            Path("src/ipc/fs.rs"),
            "async fn probe_existing_listener(postfix: &str)",
            "pub(super) ",
            before=True,
        )
        insert_once(
            Path("src/server.rs"),
            "mod service;\n",
            "#[cfg(test)]\npub(crate) use service::Service as E2eTerminalService;\n",
        )
    elif sys.platform == "darwin":
        insert_once(
            Path("src/ipc/auth.rs"),
            "        peer_pid_from_fd(self.inner.get_ref().as_raw_fd())\n",
            "        #[cfg(test)]\n"
            "        if let Some(pid) = super::unix_credentials::e2e_peer_tests::simulated_url_pid() {\n"
            "            return Some(pid);\n"
            "        }\n",
            before=True,
        )


def register_windows_fixture():
    for module in ("flutter", "ui"):
        with Path(f"src/{module}.rs").open("a", encoding="utf-8") as source:
            source.write(
                '\n#[cfg(all(test, windows))]\n#[path = "../../e2e/pr119/windows_cm_listener_tests.rs"]\n'
                'mod windows_cm_listener_tests;\n'
            )

    # Only the private pipe fixtures supply synthetic identity observations.
    path = Path("src/ipc/windows.rs")
    with path.open("a", encoding="utf-8") as source:
        source.write(
            '\n#[cfg(test)]\n#[path = "../../../e2e/pr119/windows_pipe_tests.rs"]\n'
            'pub(super) mod e2e_pipe_tests;\n'
        )
    insert_once(
        path,
        "fn server_pid(pipe: HANDLE) -> ResultType<u32> {\n",
        "    #[cfg(test)]\n"
        "    if let Some(pid) = e2e_pipe_tests::simulated_server_pid() {\n"
        "        return Ok(pid);\n"
        "    }\n",
    )
    insert_once(
        Path("src/ipc/auth.rs"),
        "        let expected_sid = expected_sid_result\n",
        "        #[cfg(test)]\n"
        "        let expected_sid_result = super::ipc_windows::e2e_pipe_tests::expected_account()\n"
        "            .map(Ok).or(expected_sid_result);\n",
        before=True,
    )
    insert_once(
        Path("src/ipc/auth.rs"),
        "        let peer_is_elevated = peer_is_elevated_result\n",
        "        #[cfg(test)]\n"
        "        let peer_is_elevated_result = if super::ipc_windows::e2e_pipe_tests::expected_account().is_some() {\n"
        "            Some(Ok(false))\n"
        "        } else {\n"
        "            peer_is_elevated_result\n"
        "        };\n",
        before=True,
    )
    insert_once(
        path,
        "    let owner_string = sid_string(owner)?;\n",
        "    #[cfg(test)]\n"
        "    let private_owner = e2e_pipe_tests::private_main_owner(required_owner)?;\n"
        "    #[cfg(test)]\n"
        "    let required_owner = private_owner.as_deref().or(required_owner);\n",
    )
    cm = Path("src/ipc/windows_cm.rs")
    insert_once(cm, "async fn verify_system_host(client_pid: u32)", "pub(super) ", before=True)
    insert_once(
        cm,
        '    let main_path = Config::ipc_path("");\n',
        "    #[cfg(test)]\n"
        "    let main_path = super::e2e_pipe_tests::protected_main_path().unwrap_or(main_path);\n",
    )


def main():
    out = Path(os.environ["RUNNER_TEMP"]) / "pr119-evidence"
    frontend = os.environ["RD_FRONTEND"]
    pr = os.environ["RD_VARIANT"] == "pr"
    if pr and sys.platform in {"linux", "darwin"}:
        register_unix_fixture()
    if pr and sys.platform == "win32":
        register_windows_fixture()
    executable = build_test_binary(frontend, out.parent / "pr119-cargo.jsonl")
    with executable.open("rb") as artifact:
        digest = hashlib.file_digest(artifact, "sha256").hexdigest()
    with (out / "provenance.txt").open("a", encoding="utf-8") as log:
        log.write(f"Native test executable SHA-256: {digest}\n")
    required = platform_tests(frontend) if pr else []
    run_tests(executable, out / "native.txt", required)


if __name__ == "__main__":
    main()
