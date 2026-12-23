"""Offline delivery-rate comparisons on an already captured synthetic viewer trace."""
from win_viewer import HELD_MOVE, MOVE_PACKET, MS, RATES

SLOW_FACTOR = 4
GROUPS = ("full", "fewer", "spaced", "repeat")


def trials(control, cursor_only, rates=RATES):
    speeds = (max(rates),) if control else rates
    groups = GROUPS if control else ("original",)
    buttons = (False,) if cursor_only else (False, True)
    return [(hz, drag, group) for drag in buttons for hz in speeds for group in groups]


def timeline(plan, group):
    if group in ("original", "full", "repeat"):
        return plan
    if group == "spaced":
        return [(t * SLOW_FACTOR, k, point) for t, k, point in plan]
    if group != "fewer":
        raise ValueError("Unknown comparison")
    # Retain each button and the last position per millisecond at its original time.
    result = []
    for row in plan:
        t, kind, _ = row
        if (result and kind in (MOVE_PACKET, HELD_MOVE) and kind == result[-1][1]
                and t // MS == result[-1][0] // MS):
            result[-1] = row
        else:
            result.append(row)
    return result
