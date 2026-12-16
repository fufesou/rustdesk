"""Build the pinned RustDesk source and run only the isolated LAN tests."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

APP = Path("app")
BASE = Path("baseline")
SUMMARY = Path(os.environ["RUNNER_TEMP"]) / "lan-results.md"
TIMEOUT = 60
EXPECTED = {
    "runner::receiving_a_peer_does_not_extend_the_scan",
    "runner::changing_ips_leave_room_for_a_second_wake_on_lan_mac",
    "discovery::tests::full_cache_only_refreshes_existing_peers",
    "runner::legacy_and_pr_share_loopback_replies_and_saved_peers",
    "runner::slow_interface_enumeration_keeps_immediate_replies",
    "runner::exact_username_wins_when_legacy_ids_repeat",
    "runner::incremental_updates_and_final_save_reach_disk",
    "runner::existing_cache_is_retained_at_and_above_capacity",
    "runner::rediscovery_replaces_interfaces_but_offline_scans_keep_wake_targets",
    "runner::interface_limit_and_usable_macs_survive_refresh",
    "runner::field_limits_are_in_bytes",
    "runner::shared_receive_budget_and_queue_are_finite",
}


def record(line):
    print(line, flush=True)
    with SUMMARY.open("a", encoding="utf-8") as summary:
        summary.write(line + "\n")


def revision(path, ref="HEAD"):
    return subprocess.check_output(
        ["git", "-C", str(path), "rev-parse", ref], text=True
    ).strip()


def check_sources():
    if os.environ.get("GITHUB_REPOSITORY") != "fufesou/rustdesk":
        raise RuntimeError("Use the isolated fork runner")
    for directory, key in [(APP, "PR_SOURCE"), (BASE, "BASE_SOURCE")]:
        if revision(directory) != os.environ[key]:
            raise RuntimeError(f"Wrong source in {directory}")
        if revision(directory, "HEAD:libs/hbb_common") != os.environ["COMMON_SOURCE"]:
            raise RuntimeError(f"Unexpected shared schema in {directory}")
    if revision(APP / "libs/hbb_common") != os.environ["COMMON_SOURCE"]:
        raise RuntimeError("Wrong checked-out hbb_common revision")
    if revision(BASE, "HEAD:src/lan.rs") != os.environ["LEGACY_LAN"]:
        raise RuntimeError("Unexpected legacy LAN blob")
    for path in ["src/lan.rs", "src/lan/discovery.rs"]:
        if revision(".", "HEAD:" + path) != revision(APP, "HEAD:" + path):
            raise RuntimeError(f"Runner and PR differ in {path}")
    record(f"## LAN discovery on {os.environ['RUNNER_LABEL']}\n")
    record(f"- Image {os.getenv('ImageOS')} {os.getenv('ImageVersion')}")
    record(f"- Test branch `{os.environ['GITHUB_SHA']}`")
    record(f"- PR `{revision(APP)}` and baseline `{revision(BASE)}`")
    record(f"- Shared schema `{os.environ['COMMON_SOURCE']}`")
    record(f"- Baseline LAN blob shared with 1.5.5 `{os.environ['LEGACY_LAN']}`")


def build():
    # Only the disposable PR build can select the slow interface provider.
    with (APP / "src/lan.rs").open("a", encoding="utf-8") as source:
        source.write(
            '\n#[cfg(test)]\nuse runner::test_net as default_net;\n'
            '#[cfg(test)]\nmod runner {\n'
            '    include!(concat!(env!("CARGO_MANIFEST_DIR"), "/../e2e/pr122/lan_tests.rs"));\n'
            '}\n'
        )
    command = [
        "cargo", "test", "--locked", "-p", "rustdesk", "--lib", "--no-run",
        "--message-format=json-render-diagnostics",
    ]
    log = Path(os.environ["RUNNER_TEMP"]) / "lan-build.jsonl"
    with log.open("w", encoding="utf-8") as output:
        subprocess.run(command, cwd=APP, stdout=output, check=True)
    for line in log.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if (item.get("reason") == "compiler-artifact" and item["target"]["name"] == "librustdesk"
                and item["profile"]["test"] and item.get("executable")):
            return Path(item["executable"]).resolve(strict=True)
    raise RuntimeError("Missing RustDesk test binary")


def run(executable):
    with executable.open("rb") as binary:
        record(f"- Native test binary SHA-256 `{hashlib.file_digest(binary, 'sha256').hexdigest()}`\n")
    expected = EXPECTED.copy()
    if sys.platform == "win32":
        expected.add("runner::windows_datagram_error_allows_the_next_reply")
    # LanPeers uses the process-wide app name. Serialize these isolated cases.
    result = subprocess.run(
        [str(executable), "lan::", "--test-threads=1", "--format=pretty"],
        cwd=APP, timeout=TIMEOUT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", check=False,
    )
    passed = set(re.findall(r"^test lan::([\w:]+) \.\.\. ok$", result.stdout, re.M))
    for name in sorted(expected):
        record(f"- {'PASS' if name in passed else 'MISSING OR FAILED'} `{name}`")
    if result.returncode or expected - passed:
        locations = re.findall(r"\b[\w./\\-]+\.rs:\d+:\d+", result.stdout)
        raise RuntimeError(f"LAN tests exited with {result.returncode}. Locations {locations}")
    record(f"\n**Passed {len(passed)} LAN tests.**")


if __name__ == "__main__":
    check_sources()
    run(build())
