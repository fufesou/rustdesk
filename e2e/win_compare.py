"""Compare two Windows receivers, keeping the ARM cursor-only experiment separate."""
import json
import os
from pathlib import Path

from win_follow import FOLLOW_RATES
from win_viewer import RATES

# Three frame periods at 60 Hz, used only to flag a backlog after the sender stops.
TAIL_LIMIT_MS = 50
CASES = [(hz, drag) for drag in (False, True) for hz in RATES]


def tail(row):
    return row["up_ms"] if row["drag"] else row["cursor_ms"]


def check_motion(rows):
    if [(r["hz"], r["drag"]) for r in rows] != CASES:
        raise AssertionError("Incomplete receiver traces")
    for row in rows:
        if not row["valid"] or not row["replay"] or not row["final_ok"]:
            raise AssertionError("Incorrect endpoint")
        if tail(row) >= TAIL_LIMIT_MS:
            raise AssertionError(f"Input backlog at {row['hz']} Hz: {tail(row)} ms")


def compare(before, after):
    for master, candidate in zip(before, after, strict=True):
        fields = ("hz", "drag", "injected", "version")
        if any(master[key] != candidate[key] for key in fields):
            raise AssertionError("Unmatched source traces")
        print("COMPARE", json.dumps(dict(hz=master["hz"], drag=master["drag"],
              moves=master["injected"], base_ms=tail(master), fix_ms=tail(candidate))))
    check_motion(after)


def compare_cursor(rows):
    from win_receiver import HOST_RATES

    if [row["hz"] for row in rows] != HOST_RATES * 2:
        raise AssertionError("Incomplete or unmatched ARM cursor trials")
    if any(r["drag"] or r["up_ms"] is not None or r.get("replay") or
           not r["valid"] or not r["final_ok"] or r["version"] != "1.5.5" for r in rows):
        raise AssertionError("Unexpected ARM cursor result")
    size = len(HOST_RATES)
    for base, fix in zip(rows[:size], rows[size:], strict=True):
        print("ARM CURSOR", fix["hz"], base["injected"], fix["injected"], tail(base), tail(fix))
        if tail(fix) >= TAIL_LIMIT_MS:
            raise AssertionError(f"ARM cursor backlog at {fix['hz']} Hz: {tail(fix)} ms")


def verify():
    lines = Path("timing.log").read_text(encoding="utf-8").splitlines()
    motion = [json.loads(s[5:]) for s in lines if s.startswith("HOST {")]
    clicks = [json.loads(s[7:]) for s in lines if s.startswith("FOLLOW {")]
    if os.environ.get("CURSOR_ONLY") == "true":
        if clicks:
            raise AssertionError("Unexpected click in cursor-only run")
        return compare_cursor(motion)
    if len(motion) != 2 * len(CASES) or [r["hz"] for r in clicks] != list(FOLLOW_RATES) * 2:
        raise AssertionError("Missing comparison results")
    for base, fix in zip(clicks, clicks[len(FOLLOW_RATES):]):
        print("COMPARE follow", fix["hz"], base["click_up_ms"], fix["click_up_ms"],
              "observed window changes", fix["changes_during_drag"])
        if not fix["click_ok"] or not fix["drop_ok"] or fix["click_up_ms"] >= TAIL_LIMIT_MS:
            raise AssertionError("Incorrect or delayed follow-up click")
    compare(motion[:len(CASES)], motion[len(CASES):])


if __name__ == "__main__":
    verify()
