// Suspend packet delivery and device callbacks together. The first sound
// after the pause may be the reserve left over from the previous recovery.
const RESERVE_BLOCKS: usize = 40 / BLOCK_MS;
const PAUSE_BLOCKS: usize = 240 / BLOCK_MS;
const BETWEEN_BATCHES: usize = 20 / BLOCK_MS;

#[test]
fn resume_with_buffered_sound() {
    // Moving one packet to the second batch drops the initial surplus from 140 to 130 ms.
    for (callback_ms, refill_ms, deferred_ms, previously_on_time) in [
        (10, 50, 0, true),
        (30, 60, 0, true),
        (10, 70, 0, true),
        (10, 90, 190, true),
        (10, 90, 200, false),
        (10, 90, 230, false),
        (10, 90, 300, false),
    ] {
        let mut stream = Stream::new(STEREO);
        stream.advance(SECOND);
        for _ in 0..RESERVE_BLOCKS {
            stream.submit();
        }
        let refill = refill_ms / BLOCK_MS;
        let deferred = deferred_ms / BLOCK_MS;
        drain_reserve(&mut stream, callback_ms / BLOCK_MS, refill);
        for _ in deferred..PAUSE_BLOCKS + refill {
            stream.submit();
        }
        stream.advance(BETWEEN_BATCHES);
        for _ in 0..deferred {
            stream.submit();
        }
        stream.advance(RECOVERY_BLOCKS - refill - BETWEEN_BATCHES);
        let lag = stream.lag_ms();
        println!("issue534 {LABEL} buffered callback_ms={callback_ms} refill_ms={refill_ms} deferred_ms={deferred_ms} lag_after_2s_ms={lag}");
        if LABEL == "candidate" || (LABEL == "before_split_fix" && previously_on_time) {
            assert!(lag <= MAX_LAG_MS, "playback still lags by {lag} ms");
        } else {
            assert_eq!(lag, PAUSE_BLOCKS * BLOCK_MS + refill_ms);
        }
    }
}

fn drain_reserve(stream: &mut Stream, callback: usize, refill: usize) {
    let samples = stream.output.len();
    assert_eq!(refill % callback, 0);
    stream.output.resize(samples * callback, 0.0);
    for pos in (0..refill).step_by(callback) {
        stream.consume();
        for (block, pcm) in stream.output.chunks_exact(samples).enumerate() {
            assert_eq!(pcm.last() != Some(&0.0), pos + block < RESERVE_BLOCKS);
        }
    }
    stream.output.resize(samples, 0.0);
}
