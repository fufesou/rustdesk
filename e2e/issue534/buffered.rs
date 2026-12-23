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
        if matches!(
            LABEL,
            "candidate" | "before_continuous_fix" | "before_prefetch_fix" | "before_paired_fix"
        ) || (LABEL == "before_split_fix" && previously_on_time)
        {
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

#[test]
fn uninterrupted_refill() {
    const PAUSE: usize = 300 / BLOCK_MS;
    const FIRST_AT: usize = 20 / BLOCK_MS;
    const FIRST_BATCH: usize = 120 / BLOCK_MS;
    const SECOND_AT: usize = FIRST_AT + 50 / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..RESERVE_BLOCKS {
        stream.submit();
    }
    stream.advance(SECOND);
    assert_eq!(stream.lag_ms(), RESERVE_BLOCKS * BLOCK_MS);
    for block in 0..RECOVERY_BLOCKS {
        let arrivals = match block {
            FIRST_AT => FIRST_BATCH,
            SECOND_AT => PAUSE + SECOND_AT + 1 - FIRST_BATCH,
            _ if block > SECOND_AT => 1,
            _ => 0,
        };
        for _ in 0..arrivals {
            stream.submit();
        }
        stream.consume();
        assert!(stream
            .output
            .chunks_exact(STEREO.channels)
            .all(|frame| frame[0] > 0.0 && frame[0] == -frame[1]));
    }
    let lag = stream.lag_ms();
    println!("issue534 {LABEL} continuous lag_after_2s_ms={lag}");
    assert_eq!(
        lag <= MAX_LAG_MS,
        matches!(
            LABEL,
            "candidate" | "before_prefetch_fix" | "before_paired_fix"
        )
    );
}

fn prefetched_stream(steady: usize, early: usize) -> Stream {
    const BUFFERED: usize = 110 / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    for _ in 0..BUFFERED {
        stream.submit();
    }
    stream.advance(steady);
    for _ in 0..early {
        stream.submit();
    }
    stream.advance(1);
    stream
}

fn silent_frames(stream: &Stream) -> usize {
    stream
        .output
        .chunks_exact(STEREO.channels)
        .filter(|frame| frame[0] == 0.0 || frame[1] == 0.0)
        .count()
}

#[test]
fn larger_callback_after_prefetch() {
    const STEADY: usize = 850 / BLOCK_MS;
    const EARLY: usize = 150 / BLOCK_MS;
    const DRAIN: usize = 130 / BLOCK_MS;
    const LARGE: usize = 80 / BLOCK_MS;
    let mut stream = prefetched_stream(STEADY, EARLY);
    for _ in 0..DRAIN {
        stream.consume();
    }
    stream.output.resize(LARGE * stream.input.len(), 0.0);
    stream.consume();
    let silent = silent_frames(&stream);
    println!("issue534 {LABEL} prefetch silent_frames={silent}");
    assert_eq!(silent > 0, LABEL == "before_prefetch_fix");
}

#[test]
fn repeated_delays_after_prefetch() {
    const EARLY: usize = 100 / BLOCK_MS;
    const FIRST: usize = 910 / BLOCK_MS;
    const NEXT: usize = 1_940 / BLOCK_MS;
    const DELAY: usize = 80 / BLOCK_MS;
    let mut stream = prefetched_stream(FIRST - 1, EARLY);
    for _ in 0..DELAY {
        stream.consume();
        assert_eq!(silent_frames(&stream), 0);
    }
    for _ in 0..DELAY {
        stream.submit();
    }
    stream.advance(NEXT - FIRST - DELAY);
    let mut silent = 0;
    for _ in 0..DELAY {
        stream.consume();
        silent += silent_frames(&stream);
    }
    println!("issue534 {LABEL} paired silent_frames={silent}");
    assert_eq!(silent > 0, LABEL == "before_paired_fix");
}
