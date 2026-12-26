#[test]
fn catch_up_after_staged_delivery() {
    // Time already dry, first packet group, output callback and backlog in milliseconds.
    for (dry, first, callback, backlog) in [
        (120, 20, BLOCK_MS, 120),
        (300, 20, 30, 300),
        (300, 90, 100, 300),
        (0, 40, BLOCK_MS, 300),
    ] {
        let mut stream = Stream::new(STEREO);
        for _ in 0..dry / BLOCK_MS {
            stream.consume();
        }
        for _ in 0..first / BLOCK_MS {
            stream.submit();
        }
        let samples = stream.input.len();
        stream.output.resize(samples * callback / BLOCK_MS, 0.0);
        for _ in 0..(first + BLOCK_MS) / callback {
            stream.consume();
        }
        stream.output.resize(samples, 0.0);
        for _ in 0..=backlog / BLOCK_MS {
            stream.submit();
        }
        stream.advance(RECOVERY_BLOCKS - first / BLOCK_MS - 1);
        let lag = stream.lag_ms();
        println!("issue534 {LABEL} restart dry={dry} first={first} callback={callback} backlog={backlog} lag_after_2s_ms={lag}");
        assert_eq!(lag > MAX_LAG_MS, AFFECTED);
    }
}

#[test]
fn callback_resize_during_restart() {
    const INITIAL_MS: usize = 960;
    const LARGE_FRAMES: usize = 3_072;
    const SMALL_FRAMES: usize = 64;
    const FIRST_MS: usize = 20;
    const BACKLOG_MS: usize = 300;
    let mut stream = Stream::new(STEREO);
    stream.consume();
    stream.advance(INITIAL_MS / BLOCK_MS);
    stream.output.resize(LARGE_FRAMES * STEREO.channels, 0.0);
    stream.consume();
    for _ in 0..FIRST_MS / BLOCK_MS {
        stream.submit();
    }
    stream.output.resize(SMALL_FRAMES * STEREO.channels, 0.0);
    stream.consume();
    stream.output.resize(stream.input.len(), 0.0);
    for _ in 0..BACKLOG_MS / BLOCK_MS {
        stream.submit();
    }
    for _ in 0..RECOVERY_BLOCKS {
        stream.advance(1);
        assert!(stream.lag_ms() <= BACKLOG_MS + FIRST_MS);
    }
    let lag = stream.lag_ms();
    println!("issue534 {LABEL} resize lag_after_2s_ms={lag}");
    assert_eq!(lag > MAX_LAG_MS, AFFECTED);
}

#[test]
fn frequent_jitter_after_a_stall() {
    // Callback frames, stall, period and withheld portion of each period in ms.
    for (frames, stall, period, hold) in [(64, 110, 20, 5..15), (PACKET, 120, 37, 2..29)] {
        mixed_delivery(frames, stall, (period, 0..0));
        mixed_delivery(frames, stall, (period, hold));
    }
}

const ISOLATED_BATCHES: [(usize, usize); 3] = [(1_500, 3), (1_520, 4), (2_600, 1)];
const DELAY_MS: usize = 100;
const PERIOD_SECS: usize = 3;

#[test]
fn periodic_opus_delivery_with_isolated_batches() {
    check_isolated_batches(ISOLATED_BATCHES);
    check_isolated_batches([(1_200, 3), (1_220, 4), (2_800, 1)]);
}

fn check_isolated_batches(schedule: [(usize, usize); 3]) {
    let batches = schedule.map(|(ms, extra)| (ms * RATE / MILLIS, extra));
    for hz in CODEC_RATES {
        let packets = encode_tone(hz, PERIOD_SECS);
        for frames in CALLBACKS.into_iter().chain([2 * PACKET]) {
            let gaps = late_packets(
                frames,
                (DELAY_MS, PERIOD_SECS, &batches),
                receiver(hz, &packets),
            );
            println!("issue534 {LABEL} isolated opus_hz={hz} frames={frames} batches={schedule:?} gaps_ms={gaps:?}");
            assert!(gaps[0] >= DELAY_MS - BLOCK_MS);
            assert_eq!(gaps[1..], [0; EVENTS - 1]);
        }
    }
}

#[test]
fn callback_pause_with_early_packets() {
    const PAUSE: usize = 90 / BLOCK_MS;
    const BATCH_COUNT: usize = 2;
    const INTERVAL: usize = PERIOD_SECS * SECOND / BATCH_COUNT;
    const BATCH: usize = 3;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..PAUSE {
        stream.submit();
    }
    for _ in 0..BATCH_COUNT {
        for _ in 0..BATCH {
            stream.submit();
        }
        for _ in 0..BATCH {
            stream.consume();
        }
        stream.advance(INTERVAL - BATCH);
    }
    for remaining in (0..PAUSE).rev() {
        stream.consume();
        assert_eq!(stream.lag_ms(), remaining * BLOCK_MS);
    }
}

#[test]
fn widely_spaced_batches_after_a_short_callback_pause() {
    const PAUSE: usize = 95 * RATE / MILLIS;
    const PERIOD: usize = SECONDS_PER_MINUTE * RATE;
    const FRAMES: usize = DESKTOP_CALLBACK_FRAMES;
    const EXTRA: usize = 2;
    let mut stream = callbacks(FRAMES);
    for pos in (0..RATE).step_by(FRAMES) {
        if stream.sent * PACKET < pos + FRAMES {
            stream.submit();
        }
        stream.consume();
    }
    for minute in 0..EVENTS {
        for pos in (0..PERIOD).step_by(FRAMES) {
            let early = if pos == 0 { EXTRA } else { 0 };
            let due = SECOND + (minute * PERIOD + pos + PAUSE).div_ceil(PACKET) + early;
            while stream.sent < due {
                stream.submit();
            }
            stream.consume();
            assert_ne!(stream.output.last(), Some(&0.0));
        }
        // A skipped packet advances the output marker and reduces the remaining lag.
        let lag = stream.lag_ms();
        println!("issue534 {LABEL} sparse minute={} lag_ms={lag}", minute + 1);
        assert_eq!(lag, PAUSE.div_ceil(PACKET) * BLOCK_MS);
    }
}

#[test]
fn repeated_delays_with_early_arrivals() {
    for (delay, period) in [
        (100, 3_000),
        (120, 2_000),
        (120, 2_030),
        (300, 2_000),
        (300, 2_200),
    ] {
        check_reserve(delay, period, &[]);
    }
    check_reserve(100, 3_000, &[(1_500, 1)]);
    check_reserve(100, 3_000, &[(1_500, 3), (2_500, 1)]);
    check_reserve(DELAY_MS, PERIOD_SECS * MILLIS, &ISOLATED_BATCHES);
    for group in [3, 4] {
        let early = (110..3_100)
            .step_by(group * BLOCK_MS)
            .map(|ms| (ms, group - 1));
        check_reserve(100, 3_100, &early.collect::<Vec<_>>());
    }
}

fn check_reserve(delay: usize, period: usize, batches: &[(usize, usize)]) {
    let mut stream = Stream::new(STEREO);
    stream.advance(1);
    let start = stream.sent;
    for due in 1..=period / BLOCK_MS {
        let early = batches.iter().find(|(ms, _)| *ms == due * BLOCK_MS);
        let expected = start + due + early.map_or(0, |(_, extra)| *extra);
        while due * BLOCK_MS > delay && stream.sent < expected {
            stream.submit();
        }
        stream.consume();
    }
    assert_eq!(stream.sent - start, period / BLOCK_MS);
    for remaining in (0..delay / BLOCK_MS).rev() {
        stream.consume();
        assert_eq!(
            stream.lag_ms(),
            remaining * BLOCK_MS,
            "delay={delay}, period={period}"
        );
    }
}

#[test]
fn split_android_capture_preserves_playback() {
    const SECONDS: usize = 120;
    const WARMUP: usize = 3 * RATE;
    const ONE_MS: usize = RATE / MILLIS;
    // Capture size in ms, empty poll in ms, packet spacing in us, output frames.
    const CASES: [(usize, usize, usize, usize); 3] = [
        (320, 100, 250, PACKET),
        (320, 101, 125, DESKTOP_CALLBACK_FRAMES),
        (160, 101, 500, PACKET),
    ];
    let packets = encode_tone(STEREO.hz, SECONDS / EVENTS);
    let longest = CASES.map(|(capture, poll, spacing, frames)| {
        let mut submit = receiver(STEREO.hz, &packets);
        let mut stream = callbacks(frames);
        let mut gaps = Gaps::default();
        let mut arrivals = Vec::with_capacity(SECONDS * SECOND);
        let mut sent_at = 0;
        for ready in (0..SECONDS * RATE).step_by(capture * ONE_MS) {
            // The sender sleeps only while waiting for the next capture block.
            while sent_at < ready {
                sent_at += poll * ONE_MS;
            }
            for _ in 0..capture / BLOCK_MS {
                sent_at += spacing * ONE_MS / MILLIS;
                arrivals.push(sent_at);
            }
        }
        for tick in (0..SECONDS * RATE).step_by(frames) {
            while arrivals.get(stream.sent).is_some_and(|&due| due <= tick) {
                submit(&mut stream);
            }
            stream.consume();
            if tick >= WARMUP {
                gaps.observe(0, &stream.output);
            }
        }
        assert_eq!(stream.sent, SECONDS * SECOND);
        let quiet = gaps.longest[0];
        println!("issue534 {LABEL} capture_ms={capture} poll_ms={poll} spacing_us={spacing} frames={frames} longest_quiet_frames={quiet}");
        quiet
    });
    assert!(longest.iter().all(|&frames| frames < ONE_MS), "{longest:?}");
}
