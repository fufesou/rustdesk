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
