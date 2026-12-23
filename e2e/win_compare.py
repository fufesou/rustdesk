"""Compare two Windows receivers using one set of recorded synthetic traces."""
import json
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


def verify():
    lines = Path("timing.log").read_text(encoding="utf-8").splitlines()
    motion = [json.loads(s[5:]) for s in lines if s.startswith("HOST {")]
    clicks = [json.loads(s[7:]) for s in lines if s.startswith("FOLLOW {")]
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
