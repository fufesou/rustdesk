#[test]
fn periodic_opus_delivery_with_two_early_batches() {
    const PERIOD_SECS: usize = 3;
    const FIRST: usize = RATE + RATE / 2;
    const SECOND_AT: usize = FIRST + RATE;
    const CASES: [(usize, usize, usize); 3] = [(80, 5, 3), (90, 4, 2), (100, 3, 1)];
    for hz in CODEC_RATES {
        let packets = encode_tone(hz, PERIOD_SECS);
        for frames in CALLBACKS {
            for (delay, first, second) in CASES {
                let batches = [(FIRST, first), (SECOND_AT, second)];
                let gaps = late_packets(
                    frames,
                    (delay, PERIOD_SECS, &batches),
                    receiver(hz, &packets),
                );
                println!("issue534 {LABEL} two_batches opus_hz={hz} frames={frames} delay_ms={delay} early={first},{second} gaps_ms={gaps:?}");
                assert!(gaps[0] >= delay - BLOCK_MS);
                let expected = if LABEL == "pre_expiry" {
                    gaps[0] - HEADROOM_MS
                } else {
                    0
                };
                assert!(gaps[1..].iter().all(|&gap| gap == expected));
            }
        }
    }
}

#[test]
fn periodic_opus_delivery_in_groups() {
    const PERIOD_SECS: usize = 3;
    const DELAY_MS: usize = 100;
    const GROUPS_MS: std::ops::Range<usize> = 200..2_840;
    for hz in CODEC_RATES {
        let packets = encode_tone(hz, PERIOD_SECS);
        for (frames, group) in [(PACKET, 4), (64, 6)] {
            let batches: Vec<_> = GROUPS_MS
                .step_by(group * BLOCK_MS)
                .map(|ms| (ms * RATE / MILLIS, group - 1))
                .collect();
            let gaps = late_packets(
                frames,
                (DELAY_MS, PERIOD_SECS, &batches),
                receiver(hz, &packets),
            );
            println!("issue534 {LABEL} grouped opus_hz={hz} frames={frames} group={group} gaps_ms={gaps:?}");
            assert!(gaps[0] >= DELAY_MS - BLOCK_MS);
            let affected = matches!(LABEL, "pre_expiry" | "before_batch_fix");
            for &gap in &gaps[1..] {
                if affected {
                    assert!(gap >= DELAY_MS - HEADROOM_MS - BLOCK_MS);
                } else {
                    assert_eq!(gap, 0);
                }
            }
        }
    }
}

#[test]
fn jitter_after_packet_underrun() {
    for hold in [5..7, 5..8] {
        check_underrun(hold);
    }
}

fn check_underrun(hold: std::ops::Range<usize>) {
    const DELAY: usize = 120 / BLOCK_MS;
    const PERIOD: usize = 100 / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..DELAY {
        stream.consume();
    }
    for step in 0..RECOVERY_BLOCKS {
        if !hold.contains(&(step % PERIOD)) {
            while stream.sent < SECOND + DELAY + step + 1 {
                stream.submit();
            }
        }
        stream.consume();
        assert!(stream
            .output
            .chunks_exact(STEREO.channels)
            .all(|f| f[0] > 0.0 && f[0] == -f[1]));
    }
    assert_eq!(stream.sent, SECOND + DELAY + RECOVERY_BLOCKS);
    let lag = stream.lag_ms();
    let hold_ms = hold.len() * BLOCK_MS;
    println!("issue534 {LABEL} underrun_then_jitter hold_ms={hold_ms} lag_after_2s_ms={lag}");
    assert_eq!(
        lag > MAX_LAG_MS,
        matches!(LABEL, "master" | "before_batch_fix")
    );
}
