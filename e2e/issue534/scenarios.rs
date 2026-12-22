const REPRESENTATIVE_RATES: [u32; 2] = [44_100, 48_000];
const CHANNEL_COUNTS: [usize; 2] = [1, 2];
const BURST: usize = 30;
const JITTER: usize = 15;
const DROPPED: usize = 5;
const REPEATS: usize = 10;
const SHORT_STALL: usize = 3;
const MEDIA_MINUTES: usize = 10;
const SECONDS_PER_MINUTE: usize = 60;
const CLOCK_SECONDS: usize = 38;
const DESKTOP_CALLBACK_FRAMES: usize = 64;

fn verify_lag(stream: &Stream, event: &str, excess: usize) {
    let lag = stream.lag_ms();
    let Format { hz, channels } = stream.format;
    println!("issue534 {LABEL} {event} hz={hz} channels={channels} lag_ms={lag}");
    if AFFECTED {
        assert_eq!(lag, excess * BLOCK_MS);
    } else {
        assert!(lag <= MAX_LAG_MS, "stale audio after {event}: {lag} ms");
    }
}

#[test]
fn desktop_callbacks_with_unaligned_packets() {
    check_longer_callback(BURST);
    for hz in REPRESENTATIVE_RATES {
        for channels in CHANNEL_COUNTS {
            check_desktop_callbacks(Format { hz, channels });
        }
    }
}

fn check_desktop_callbacks(format: Format) {
    let mut stream = Stream::new(format);
    let packet = stream.input.len() / format.channels;
    stream
        .output
        .resize(DESKTOP_CALLBACK_FRAMES * format.channels, 0.0);
    let warmup = (format.hz as usize).div_ceil(DESKTOP_CALLBACK_FRAMES);
    let recovery = (RECOVERY_BLOCKS * packet).div_ceil(DESKTOP_CALLBACK_FRAMES);
    let mut remainder = 0;
    for index in 0..warmup + recovery {
        if index == warmup {
            assert_eq!(stream.lag_ms(), 0);
            for _ in 0..BURST {
                stream.submit();
            }
        }
        if remainder < DESKTOP_CALLBACK_FRAMES {
            stream.submit();
            remainder += packet;
        }
        remainder -= DESKTOP_CALLBACK_FRAMES;
        crate::audio_resampler::allocation_tests::assert_no_allocations(|| stream.consume());
    }
    verify_lag(&stream, "desktop_callback", BURST);
}

#[test]
fn callback_sizes_with_bursts_and_overflow() {
    const OVERFLOW_MS: usize = 4_000;
    const SIZES: [usize; 6] = [64, 128, 256, 480, 512, 1024];
    for &stall in [0, OVERFLOW_MS].iter().chain(STALLS_MS) {
        let mut maximum = 0;
        for hz in REPRESENTATIVE_RATES {
            for channels in CHANNEL_COUNTS {
                let lags = SIZES.map(|frames| burst_lag(Format { hz, channels }, frames, stall));
                maximum = maximum.max(*lags.iter().max().unwrap());
            }
        }
        println!("issue534 {LABEL} bursts stall_ms={stall} worst_lag_ms={maximum}");
        assert_eq!(maximum > MAX_LAG_MS, AFFECTED && stall > 0);
    }
}

fn burst_lag(format: Format, frames: usize, stall: usize) -> usize {
    const EARLY_PACKETS: [usize; 9] = [0, 3, 0, 1, 0, 0, 2, 0, 0];
    let mut stream = Stream::new(format);
    stream.output.resize(frames * format.channels, 0.0);
    let packet = stream.input.len() / format.channels;
    let warmup = (format.hz as usize).div_ceil(frames);
    let recovery = (RECOVERY_BLOCKS * packet).div_ceil(frames);
    for index in 0..warmup + recovery {
        let played = (index + 1) * frames;
        let due = played.div_ceil(packet);
        let early = EARLY_PACKETS[index % EARLY_PACKETS.len()];
        let extra = if index >= warmup { stall / BLOCK_MS } else { 0 };
        while stream.sent < due + extra + early {
            stream.submit();
        }
        crate::audio_resampler::allocation_tests::assert_no_allocations(|| stream.consume());
        if extra == 0 && played >= packet {
            assert_eq!(stream.lag_ms(), (stream.sent - due) * BLOCK_MS);
        }
    }
    stream.lag_ms()
}

#[test]
fn delayed_packets_and_missing_packets() {
    for hz in REPRESENTATIVE_RATES {
        for channels in CHANNEL_COUNTS {
            let mut stream = Stream::new(Format { hz, channels });
            stream.advance(SECOND);
            for _ in 0..DROPPED {
                stream.sent += 1;
                stream.consume();
            }
            assert!(stream.output.iter().all(|value| *value == 0.0));
            stream.advance(SECOND);
            assert_eq!(stream.lag_ms(), 0, "loss was mistaken for delayed audio");
            for _ in 0..BURST {
                stream.consume();
            }
            for _ in 0..BURST {
                stream.submit();
            }
            stream.advance(RECOVERY_BLOCKS);
            verify_lag(&stream, "delayed_burst", BURST);
        }
    }
}

#[test]
fn repeated_short_stalls_do_not_affect_the_other_stream() {
    let mut stalled = Stream::new(STEREO);
    let mut other = Stream::new(Format {
        hz: 44_100,
        channels: 1,
    });
    for _ in 0..REPEATS {
        for _ in 0..SHORT_STALL {
            stalled.submit();
            other.advance(1);
            assert_eq!(other.lag_ms(), 0);
        }
        for _ in 0..SECOND / REPEATS {
            stalled.advance(1);
            other.advance(1);
            assert_eq!(other.lag_ms(), 0);
        }
    }
    for _ in 0..RECOVERY_BLOCKS {
        stalled.advance(1);
        other.advance(1);
        assert_eq!(other.lag_ms(), 0);
    }
    verify_lag(&stalled, "repeated_stalls", REPEATS * SHORT_STALL);
}

#[test]
fn jitter_that_drains_preserves_every_block() {
    check_short_queue_after_jitter();
    let mut stream = Stream::new(STEREO);
    for _ in 0..REPEATS {
        for _ in 0..JITTER {
            stream.submit();
        }
        for remaining in (0..JITTER).rev() {
            stream.consume();
            assert_eq!(stream.lag_ms(), remaining * BLOCK_MS);
        }
    }
}

#[test]
fn recent_opus_tone_is_audible_after_a_stall() {
    use magnum_opus::{Application::LowDelay, Channels::Stereo, Decoder, Encoder};

    const TONE_HZ: f32 = 1_000.0;
    const AMPLITUDE: f32 = 0.5;
    const MAX_PACKET_BYTES: usize = 4_096;
    const MIN_TONE_RMS: f32 = 0.1;
    const END: usize = SECOND + BURST + RECOVERY_BLOCKS;
    let mut stream = Stream::new(STEREO);
    let mut encoder = Encoder::new(STEREO.hz, Stereo, LowDelay).unwrap();
    let mut decoder = Decoder::new(STEREO.hz, Stereo).unwrap();
    let silence = vec![0.0; stream.input.len()];
    let mut tone = silence.clone();
    for (frame, samples) in tone.chunks_exact_mut(STEREO.channels).enumerate() {
        let phase = std::f32::consts::TAU * TONE_HZ * frame as f32 / STEREO.hz as f32;
        samples.fill(AMPLITUDE * phase.sin());
    }
    for index in 0..END {
        let input = if index < END - MAX_LAG_MS / BLOCK_MS {
            &silence
        } else {
            &tone
        };
        let bytes = encoder.encode_vec_float(input, MAX_PACKET_BYTES).unwrap();
        let frames = decoder
            .decode_float(&bytes, &mut stream.input, false)
            .unwrap();
        assert_eq!(frames * STEREO.channels, stream.input.len());
        stream.pcm.append_pcm(&stream.input);
        if !(SECOND..SECOND + BURST).contains(&index) {
            stream.consume();
        }
    }
    let energy = stream
        .output
        .iter()
        .map(|sample| sample * sample)
        .sum::<f32>();
    let rms = (energy / stream.output.len() as f32).sqrt();
    println!("issue534 {LABEL} opus_tone_rms={rms:.5}");
    assert_eq!(rms > MIN_TONE_RMS, !AFFECTED);
}

#[test]
fn skipping_stale_pcm_preserves_the_output_fade() {
    const AMPLITUDE: f32 = 0.8;
    const MAX_SAMPLE_STEP: f32 = 0.01;
    let mut stream = Stream::new(STEREO);
    let mut previous = 0.0_f32;
    let mut maximum_step = 0.0_f32;
    // The skipped interval spans a polarity change. A hard jump would click.
    for index in 0..SECOND + BURST {
        let sign = if index < SECOND + BURST / 2 {
            1.0
        } else {
            -1.0
        };
        stream.input.fill(sign * AMPLITUDE);
        stream.pcm.append_pcm(&stream.input);
        if index < BURST {
            continue;
        }
        stream.consume();
        for &sample in stream.output.iter().step_by(STEREO.channels) {
            maximum_step = maximum_step.max((sample - previous).abs());
            previous = sample;
        }
    }
    println!("issue534 {LABEL} maximum_step={maximum_step:.5}");
    assert_eq!(previous, if AFFECTED { AMPLITUDE } else { -AMPLITUDE });
    assert!(maximum_step <= MAX_SAMPLE_STEP);
}

#[test]
fn ten_minutes_of_uninterrupted_media() {
    let mut stream = Stream::new(STEREO);
    for _ in 0..MEDIA_MINUTES * SECONDS_PER_MINUTE * SECOND {
        stream.advance(1);
        assert_eq!(stream.lag_ms(), 0);
    }
}

#[test]
fn ten_minutes_of_sender_clock_drift() {
    const EXTRA_EVERY: usize = 2_000; // One extra packet per 2,000 blocks is +500 ppm.
    const BLOCKS: usize = MEDIA_MINUTES * SECONDS_PER_MINUTE * SECOND;
    let mut stream = Stream::new(STEREO);
    let mut behind = 0;
    for tick in 1..=BLOCKS {
        if tick % EXTRA_EVERY == 0 {
            stream.submit();
        }
        stream.advance(1);
        behind = if stream.lag_ms() > MAX_LAG_MS {
            behind + 1
        } else {
            0
        };
        if !AFFECTED {
            assert!(behind <= RECOVERY_BLOCKS);
        }
    }
    stream.advance(RECOVERY_BLOCKS);
    verify_lag(&stream, "sender_drift_500ppm", BLOCKS / EXTRA_EVERY);
}

// Run this case in its own process so the old shared 12 s timer starts fresh.
#[test]
fn wall_clock_recovery() {
    use std::time::{Duration, Instant};
    let mut stream = Stream::new(STEREO);
    let start = Instant::now();
    for index in 0..CLOCK_SECONDS * SECOND {
        let due = Duration::from_millis((index * BLOCK_MS) as u64);
        std::thread::sleep(due.saturating_sub(start.elapsed()));
        stream.submit();
        if !(SECOND..2 * SECOND).contains(&index) {
            stream.consume();
        }
        if (index + 1) % SECOND == 0 {
            let second = (index + 1) / SECOND;
            let lag = stream.lag_ms();
            println!("issue534 {LABEL} elapsed_s={second} lag_ms={lag}");
            if second >= 4 && !AFFECTED {
                assert!(lag <= MAX_LAG_MS);
            }
        }
    }
    if AFFECTED {
        assert!(stream.lag_ms() > MAX_LAG_MS);
    }
}
