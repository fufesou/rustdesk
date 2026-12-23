"""Time only the existing server calls in an ephemeral Windows 1.4.9 build."""
import json
from pathlib import Path
import sys
import tempfile

SOURCE = Path("app/src/server")


def insert_once(text, marker, *, before="", after=""):
    if text.count(marker) != 1:
        raise ValueError(f"Unexpected source at {marker!r}")
    return text.replace(marker, before + marker + after)


def queued(text):
    if "motion_cost::Cost" in text:
        raise ValueError("Input queue timing already present")
    text = insert_once(text, "struct InputMouse {", after="\n    submitted: std::time::Instant,")
    text = insert_once(text, ".send(MessageInput::Mouse(InputMouse {",
                       after="\n                submitted: std::time::Instant::now(),")
    text = insert_once(text, "let mut block_input_mode = false;",
                       after="\n        let mut cost = super::input_service::motion_cost::Cost::default();")
    text = insert_once(text, "MessageInput::Mouse(mouse_input) => {", after="""
                        let start = std::time::Instant::now();
                        let wait = start.duration_since(mouse_input.submitted);""")
    return insert_once(text, "mouse_input.show_cursor,\n                        );", after="""
                        let event = &mouse_input.msg;
                        let packet = (event.mask, event.x, event.y);
                        if let Some(row) = cost.record(packet, wait, start.elapsed()) {
                            if let Err(err) = row.write() {
                                log::error!("Failed to write test timing {}", err);
                            }
                        }""")


def stages(text):
    if "mod motion_cost" in text:
        raise ValueError("Stage timing already present")
    text = insert_once(text, "pub fn handle_mouse_simulation_", before="""
pub(crate) mod motion_cost {
    include!(concat!(env!("CARGO_MANIFEST_DIR"), "/../e2e/win_timing.rs"));
}

""")
    mark = "    crate::platform::windows::try_change_desktop();\n    let buttons = evt.mask >> 3;"
    text = insert_once(text, mark, before="    let desktop_start = std::time::Instant::now();\n",
                       after="\n    let desktop_cost = desktop_start.elapsed();")
    return insert_once(text, "            en.mouse_move_to(evt.x, evt.y);",
                       before="            let move_start = std::time::Instant::now();\n",
                       after="\n            motion_cost::stages(desktop_cost, move_start.elapsed());")


def prepare():
    for name, transform in (("connection.rs", queued), ("input_service.rs", stages)):
        path = SOURCE / name
        path.write_text(transform(path.read_text(encoding="utf-8")), encoding="utf-8")


def report():
    path = Path(tempfile.gettempdir()) / "motion-cost.csv"
    rows = path.read_text().splitlines()
    runs = [json.loads(line[5:]) for line in Path("timing.log").read_text(encoding="utf-8").splitlines()
            if line.startswith("HOST {")]
    if not rows or len(runs) != len(rows) * 2:
        raise AssertionError(f"Missing timing rows: {len(rows)} timed, {len(runs)} runs")
    for row, case in zip(rows, runs[len(rows):]):
        n, missing, desk, movement, service, longest, tail = map(int, row.split(","))
        if missing or n != case["injected"] + 2 or service < desk + movement:
            raise AssertionError(f"Incomplete measurement: {row} for {case}")
        data = dict(hz=case["hz"], drag=case["drag"], count=n, echo_ms=case["echo_ms"],
                    tail_ms=case["cursor_ms"], max_wait_ms=round(longest/1e6, 3),
                    tail_wait_ms=round(tail/1e6, 3), mean_us=round(service/n/1e3, 2),
                    desktop_us=round(desk/n/1e3, 2), move_us=round(movement/n/1e3, 2))
        print("PROBE", json.dumps(data))


if __name__ == "__main__":
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["report"]:
        report()
    else:
        raise ValueError("Expected prepare or report")
