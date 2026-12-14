"""Keep Android E2E assertions consistent in the log and GitHub step summary."""

import os


def report_pass(case, *, text=None):
    detail = "" if text is None else f": {text!r}"
    print(f"PASS {case}{detail}", flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"- PASS {case}.\n")
