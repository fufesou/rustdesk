"""Build the pinned app plus historical playback controls in one native test binary."""

import json
import os
from pathlib import Path
import re
import subprocess


HERE = Path(__file__).resolve().parent
BEFORE_BUFFERED_FIX = "before_buffered_fix"
BEFORE_SPLIT_FIX = "before_split_fix"
BEFORE_CONTINUOUS_FIX = "before_continuous_fix"
BEFORE_PREFETCH_FIX = "before_prefetch_fix"
BEFORE_PAIRED_FIX = "before_paired_fix"
PRE_EXPIRY = "pre_expiry"
BEFORE_BATCH_FIX = "before_batch_fix"
BUFFERED_FIXES = (BEFORE_BUFFERED_FIX, BEFORE_SPLIT_FIX, BEFORE_CONTINUOUS_FIX,
                  BEFORE_PREFETCH_FIX, BEFORE_PAIRED_FIX)
CONTROLS = {
    "before_16095": "978e2e28b9d3e12b0d3589604bb6f04f13afdeda",
    "pr_16095": "c4221469d88c28545a33e5e81c4112ff375789f7",
    "pr_16146": "c297b9fbb000bf39858b58929f2fa1318d95a0b9",
    "initial_fix": "851e2560b2d254d52dad5bc166fbb979eb05bfae",
    "previous_fix": "edd8b424cc0ea100970a432a773828d716960698",
    "before_deadline_fix": "347d1024e0d0e350a1f3fa490ffcfeeffdc2c575",
    "threshold_fix": "fbb2702efca649c60182440c0756933e9c944efb",
    "before_restart_fix": "34e993130662ca9c3bd65f77e877658b437cbac5",
    BEFORE_BUFFERED_FIX: "de61edea9581bec57d2cb41fcd021472a2f25328",
    BEFORE_SPLIT_FIX: "a1ba09cab7646b7276f4726fd8f3268175d6fd0f",
    BEFORE_CONTINUOUS_FIX: "b4ccd6a59ebc7e43b4037d5ceca937b653959b64",
    BEFORE_PREFETCH_FIX: "579a7edf875df1fcfe1ae582d11747487c79f51b",
    BEFORE_PAIRED_FIX: "28b675becb1a34a2acb3a90d6aa767c5ffc2dd1f",
    PRE_EXPIRY: "e6e01d3c2a1d56c4218ddce4728eb3f1e40d8618",
    BEFORE_BATCH_FIX: "f9a2d8e51e254c09cdfc6a00e0e45eb6e8789c25",
}
EARLIER_FIXES = ("initial_fix", "previous_fix", "before_deadline_fix", "threshold_fix",
                 "before_restart_fix", PRE_EXPIRY, BEFORE_BATCH_FIX)
TIMING_CASES = ("master", *EARLIER_FIXES, "candidate")
STALLS_MS = [100, 120, 200, 300, 1000]
TIMEOUT = 60
WRITER = """
use audio_playback::{AudioPlaybackConfig, AudioPlaybackWriter as Writer};

fn open(pcm: &AudioBuffer, format: Format) -> Writer {
    let config = AudioPlaybackConfig { sample_rate: format.hz, channels: format.channels };
    Writer::new(config, pcm.0.clone(), pcm.GENERATION.clone()).unwrap()
}
"""
# Before #16095 the output was an inline CPAL closure. Only test a non-empty
# queue here. Its underrun sleep and the hardware callback are not exercised.
QUEUE_ONLY = """
struct Writer(Arc<std::sync::Mutex<ringbuf::HeapRb<f32>>>);

fn open(pcm: &AudioBuffer, _: Format) -> Writer {
    Writer(pcm.0.clone())
}

impl Writer {
    fn write_output(&mut self, output: &mut [f32]) {
        let mut queue = self.0.lock().unwrap();
        assert!(queue.occupied_len() >= output.len());
        queue.pop_slice(output);
    }
}
"""


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=TIMEOUT)


def native_writer(client):
    field, = re.findall(r"let discontinuity_generation = self\.audio_buffer\.(\d+)\.clone\(\);", client)
    return WRITER.replace("GENERATION", field)


def historical(name, sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Expected a full Git commit ID")
    if subprocess.run(["git", "cat-file", "-e", sha], capture_output=True).returncode:
        git("fetch", "--depth=1", "--no-tags", "origin", sha)
    client = git("show", f"{sha}:src/client.rs")
    start = client.index("struct AudioBuffer(")
    end = client.index("\n}", client.index("    pub fn append_pcm(", start))
    capacity, = (line for line in client.splitlines() if line.startswith("pub const AUDIO_BUFFER_MS:"))
    imports = "use std::sync::Arc;\nuse hbb_common::log;\n"
    if name != "pr_16146":
        imports += "use ringbuf::{ring_buffer::RbBase, Rb};\n"
    code = imports + capacity + "\n" + client[start:end + 2]
    code = code.replace("extern crate chrono;", "use hbb_common::chrono;")
    if name == "before_16095":
        return code + QUEUE_ONLY
    writer = git("show", f"{sha}:src/client/audio_playback.rs")
    writer = writer[:writer.index('#[cfg(test)]\n#[path = "audio_playback_tests.rs"]')]
    if "mod backlog;" in writer:
        backlog = git("show", f"{sha}:src/client/audio_playback/backlog.rs")
        writer = writer.replace("mod backlog;", "mod backlog {\n" + backlog + "\n}")
    return code + "\nmod audio_playback {\n" + writer + "\n}\n" + native_writer(client)


def suite(name, source, affected):
    render = (HERE / "render.rs").read_text()
    if name in ("master", "candidate"):
        render += (HERE / "scenarios.rs").read_text()
        render += (HERE / "restarts.rs").read_text()
    if name in TIMING_CASES:
        render += (HERE / "timing.rs").read_text()
    if name in ("master", PRE_EXPIRY, BEFORE_BATCH_FIX, "candidate"):
        render += (HERE / "early.rs").read_text()
    if name in ("master", *BUFFERED_FIXES, "candidate"):
        render += (HERE / "buffered.rs").read_text()
    return f"""
    #[cfg(test)]
    mod issue534_{name} {{
        const LABEL: &str = "{name}";
        const AFFECTED: bool = {str(affected).lower()};
        const STALLS_MS: &[usize] = &{STALLS_MS};
        {source}
        {render}
    }}
    """


def prepare(sha, baseline):
    if git("rev-parse", "HEAD").strip() != sha:
        raise ValueError("Unexpected app revision")
    controls = dict(CONTROLS)
    if sha != baseline:
        controls["master"] = baseline
    cases = [suite(name, historical(name, rev), name not in (*EARLIER_FIXES, *BUFFERED_FIXES))
             for name, rev in controls.items()]
    name = "master" if sha == baseline else "candidate"
    writer = native_writer(Path("src/client.rs").read_text())
    cases.append(suite(name, "use super::{audio_playback, AudioBuffer};\n" + writer, sha == baseline))
    with Path("src/client.rs").open("a") as app:
        app.writelines(cases)
    with Path("src/client/tests/audio_state_tests.rs").open("a") as state_tests:
        state_tests.write("\n" + (HERE / "format.rs").read_text())
    return {**controls, name: sha}


def build():
    args = ["cargo", "test", "--lib", "--locked", "--no-run", "--message-format=json-render-diagnostics"]
    output = subprocess.check_output(args, text=True)
    executables = [event["executable"] for event in map(json.loads, output.splitlines())
                   if event["reason"] == "compiler-artifact" and event.get("executable")
                   and event["target"]["name"] == "librustdesk" and event["profile"]["test"]]
    binary, = executables
    return binary


def run(binary, pattern, *extra):
    args = [binary, pattern, "--nocapture", "--test-threads=1", *extra]
    result = subprocess.run(args, timeout=TIMEOUT, stdout=subprocess.PIPE, text=True)
    print(result.stdout, flush=True)
    result.check_returncode()
    if "running 0 tests" in result.stdout:
        raise RuntimeError(f"No tests for {pattern}")
    return [line[line.index("issue534 "):] for line in result.stdout.splitlines() if "issue534 " in line]


def report_stalls(report, manifest, metrics):
    rows = {name: {} for name in manifest}
    for line in metrics:
        match = re.fullmatch(r"issue534 (\w+) stall_ms=(\d+) lag_after_2s_ms=(\d+)", line)
        if match:
            name, stall, lag = match.groups()
            rows[name][int(stall)] = lag
    stalls = sorted(rows["master"])
    if stalls != STALLS_MS or any(sorted(row) != stalls for row in rows.values()):
        raise RuntimeError("Incomplete playback comparison")
    print("\n### Extra playback lag after two seconds of resumed output (ms)\n", file=report)
    print("| Source | " + " | ".join(f"{s} ms stall" for s in stalls) + " |", file=report)
    print("| --- |" + " ---: |" * len(stalls), file=report)
    for name, row in rows.items():
        print(f"| {name} | " + " | ".join(row[s] for s in stalls) + " |", file=report)
    print("\nSequence numbers measure the rendered PCM at the callback, before hardware output.", file=report)


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or Path.cwd().name != "app":
        raise RuntimeError("Run only inside the workflow's disposable app checkout")
    manifest = prepare(os.environ["SOURCE"], os.environ["BASELINE"])
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as report:
        print(os.environ["ImageOS"], os.environ["ImageVersion"], file=report)
        for name, sha in manifest.items():
            print(f"\n{name} {sha}", file=report)
        print("\nThe pre-16095 control exercises only the populated queue.", file=report)
        binary = build()
        metrics = run(binary, "issue534_", "--skip", "wall_clock_recovery", "--skip", "callback_sizes_with_bursts",
                      "--skip", "ten_minutes_of_", "--skip", "periodic_opus_delivery")
        report_stalls(report, manifest, metrics)
        for name in TIMING_CASES:
            if name in manifest:
                metrics.extend(run(binary, f"issue534_{name}::periodic_opus_delivery"))
        for name in ("master", "candidate"):
            if name in manifest:
                metrics.extend(run(binary, f"issue534_{name}::callback_sizes_with_bursts"))
                run(binary, f"issue534_{name}::ten_minutes_of_uninterrupted_media")
                metrics.extend(run(binary, f"issue534_{name}::ten_minutes_of_sender_clock_drift"))
                metrics.extend(run(binary, f"issue534_{name}::wall_clock_recovery"))
        run(binary, "audio_")
        print("\nPassed the accelerated ten-minute streams and 38-second real-time checks.", file=report)
        print("\n<details><summary>Detailed playback measurements</summary>\n", file=report)
        print("\n".join(f"    {line}" for line in metrics), file=report)
        print("\n</details>", file=report)


if __name__ == "__main__":
    main()
