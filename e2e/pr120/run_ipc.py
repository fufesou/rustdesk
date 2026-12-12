"""Run isolated PR 120 scenarios and retain only known diagnostics."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

CASES = (
    "mouse-missing", "control-missing", "keyboard-missing", "disconnect",
    "normal", "no-ack", "control-timeout", "write", "lock",
)
TIMEOUT = 15
PANIC = "Cannot drop a runtime in a context where blocking is not allowed."
SETUP = "Control and keyboard listening, mouse missing"
DIAGNOSTICS = (
    "Await ", "KNOWN LIMIT:", "Returned original", "Keyboard peer", "Keyboard and mouse",
    "A subsequent", "Filling the send queue", "PASS ", SETUP, PANIC, "Error: ",
)


def run_case(executable, role, case):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="pr120-", suffix="-service") as directory:
        result = subprocess.run(
            [executable, case],
            env={**os.environ, "TEST_SOCKET_DIR": directory},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=TIMEOUT,
        )
    lines = result.stdout.splitlines()
    for line in lines:
        if line.startswith(DIAGNOSTICS):
            print(line)
    if role == "base" and case == "mouse-missing":
        reproduced = result.returncode == -signal.SIGABRT and SETUP in lines and PANIC in result.stdout
        if reproduced:
            print("BASELINE: confirmed the specific Tokio destructor panic and SIGABRT")
        return reproduced
    return result.returncode == 0 and f"PASS {case}" in lines and PANIC not in result.stdout


def main():
    role, executable = sys.argv[1:]
    failed = []
    for case in CASES:
        print(f"\n--- {role} / {case} ---", flush=True)
        try:
            if not run_case(executable, role, case):
                failed.append(case)
                print(f"FAIL: unexpected outcome for {case}")
        except subprocess.TimeoutExpired:
            failed.append(case)
            print(f"FAIL: {case} exceeded {TIMEOUT} seconds")
    if failed:
        raise SystemExit(f"Failed scenarios: {', '.join(failed)}")
    print(f"All {len(CASES)} {role} expectations verified")


if __name__ == "__main__":
    main()
