use crate::audio_resampler::{AudioResampler, AudioResamplerConfig};
use magnum_opus::{Application::LowDelay, Channels::Stereo, Decoder, Encoder};

const RATE: usize = STEREO.hz as usize;
const PACKET: usize = RATE / SECOND;
const CALLBACKS: [usize; 2] = [64, PACKET];
const MILLIS: usize = 1_000;
const EVENTS: usize = 5;
const CODEC_RATES: [u32; 2] = [48_000, 24_000];
const HEADROOM_MS: usize = 40;
const OVER_BUDGET: (usize, usize, bool) = (120, 3, false);
const LARGE_REPEATED_DELAY: (usize, usize, bool) = (300, 2, false);
// Late duration (ms), repeat period (s), and one early packet per period.
const DELIVERY_CASES: [(usize, usize, bool); 6] = [
    (100, 2, false),
    (120, 2, false),
    (100, 3, false),
    (100, 3, true),
    OVER_BUDGET,
    LARGE_REPEATED_DELAY,
];
const FIRST_FIX: &str = "initial_fix";
const PREVIOUS_FIX: &str = "previous_fix";
const THRESHOLD_FIX: &str = "threshold_fix";

fn callbacks(frames: usize) -> Stream {
    let mut stream = Stream::new(STEREO);
    stream.output.resize(frames * STEREO.channels, 0.0);
    stream
}

#[test]
fn interrupted_restart_after_delayed_packets() {
    const RESTARTS_MS: [(usize, usize); 4] = [(120, 20), (120, 200), (300, 20), (300, 200)];
    for (stall, first) in RESTARTS_MS {
        let mut stream = Stream::new(STEREO);
        stream.advance(SECOND);
        for _ in 0..stall / BLOCK_MS {
            stream.consume();
        }
        stream.advance(first / BLOCK_MS);
        // Half a packet without input interrupts playback inside one 20 ms marker.
        stream.output.resize(PACKET / 2 * STEREO.channels, 0.0);
        stream.consume();
        for _ in 0..stall / BLOCK_MS {
            stream.submit();
        }
        stream.advance(1);
        stream.output.resize(PACKET * STEREO.channels, 0.0);
        stream.advance(RECOVERY_BLOCKS - first / BLOCK_MS - 1);
        let lag = stream.lag_ms();
        println!("issue534 {LABEL} staged stall_ms={stall} first_ms={first} lag_after_2s_ms={lag}");
        let late = AFFECTED
            || matches!(LABEL, PREVIOUS_FIX | "before_deadline_fix")
            || (LABEL == THRESHOLD_FIX && stall == 120);
        assert_eq!(lag > MAX_LAG_MS, late);
    }
}

#[test]
fn partially_filled_first_callback() {
    for (first, deferred) in [(20, 0), (90, 0), (90, 190)] {
        let lag = partial_restart_lag(first, deferred);
        println!("issue534 {LABEL} partial first_ms={first} deferred_ms={deferred} lag_after_2s_ms={lag}");
        let on_time = matches!(LABEL, "candidate" | "pre_expiry" | "before_batch_fix")
            || (matches!(LABEL, FIRST_FIX | THRESHOLD_FIX) && deferred == 0)
            || (LABEL == "before_restart_fix" && first == 20);
        assert_eq!(lag <= MAX_LAG_MS, on_time);
    }
}

#[test]
fn alternating_callback_sizes() {
    let normal = alternating_callback_silence(false);
    let early = alternating_callback_silence(true);
    println!("issue534 {LABEL} alternating silent_frames={normal} with_early={early}");
    match LABEL {
        FIRST_FIX => assert!(early > 0),
        PREVIOUS_FIX | "before_deadline_fix" | THRESHOLD_FIX => assert!(early > normal),
        _ => assert_eq!((normal, early), (0, 0)),
    }
}

#[test]
fn jitter_after_catch_up_preserves_audio() {
    const STALL_MS: usize = 300;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..STALL_MS / BLOCK_MS {
        stream.submit();
    }
    stream.advance(RECOVERY_BLOCKS);
    let lag = stream.lag_ms();
    assert_eq!(lag > MAX_LAG_MS, AFFECTED);
    for block in 1..=HEADROOM_MS / BLOCK_MS {
        stream.consume();
        assert_eq!(stream.lag_ms() + block * BLOCK_MS, lag);
    }
    for _ in 0..HEADROOM_MS / BLOCK_MS {
        stream.submit();
    }
    stream.advance(SECOND);
    assert_eq!(stream.lag_ms(), lag);
    println!("issue534 {LABEL} after_catch_up delay_ms={HEADROOM_MS} lag_ms={lag}");
}

#[test]
fn catch_up_after_the_last_late_burst() {
    const DELAY_MS: usize = 120;
    const PERIOD: usize = 2;
    const BURST_BLOCKS: usize = DELAY_MS / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..EVENTS {
        for _ in 0..BURST_BLOCKS {
            stream.consume();
        }
        for _ in 0..BURST_BLOCKS {
            stream.submit();
        }
        stream.advance(PERIOD * SECOND - BURST_BLOCKS);
    }
    stream.advance(BURST_BLOCKS);
    let lag = stream.lag_ms();
    println!("issue534 {LABEL} after_final_burst delay_ms={DELAY_MS} lag_ms={lag}");
    assert_eq!(lag > MAX_LAG_MS, AFFECTED);
}

#[test]
fn stalls_with_periodic_packet_jitter() {
    const INTERVAL_MS: usize = 500;
    const START_MS: usize = 200;
    for frames in CALLBACKS {
        for (stall, jitter) in [(120, 30), (300, 60)] {
            mixed_delivery(frames, stall, (INTERVAL_MS, START_MS..START_MS + jitter));
        }
    }
}

fn mixed_delivery(frames: usize, stall: usize, schedule: (usize, std::ops::Range<usize>)) {
    let (interval, hold) = schedule;
    const CHECKS: [usize; 2] = [2, 10];
    const DURATION: usize = 1 + CHECKS[1];
    let mut stream = callbacks(frames);
    let per_second = RATE / frames;
    for tick in 0..DURATION * per_second {
        let phase = tick * frames * MILLIS / RATE % interval;
        let pause = if tick >= per_second {
            stall / BLOCK_MS
        } else {
            0
        };
        let due = ((tick + 1) * frames).div_ceil(PACKET) + pause;
        if tick < per_second || !hold.contains(&phase) {
            while stream.sent < due {
                stream.submit();
            }
        }
        stream.consume();
        assert_ne!(stream.output.last(), Some(&0.0), "unexpected silence");
        if CHECKS.iter().any(|sec| tick + 1 == (sec + 1) * per_second) {
            assert_eq!(stream.sent, due);
            let lag = stream.lag_ms();
            let elapsed = (tick + 1) / per_second - 1;
            println!("issue534 {LABEL} mixed frames={frames} stall={stall} jitter={} elapsed={elapsed} lag_ms={lag}", hold.len());
            assert_eq!(lag > MAX_LAG_MS, AFFECTED || LABEL == FIRST_FIX);
        }
    }
    assert_eq!(stream.sent, DURATION * SECOND + stall / BLOCK_MS);
}

fn encode_tone(hz: u32, period: usize) -> Vec<Vec<u8>> {
    const FREQ: f32 = 1_000.0;
    const AMPLITUDE: f32 = 0.5;
    const PACKET_BYTES: usize = 4_096;
    let mut encoder = Encoder::new(hz, Stereo, LowDelay).unwrap();
    let phase = std::f32::consts::TAU * FREQ / hz as f32;
    let tone = (0..hz as usize / SECOND)
        .flat_map(|n| [AMPLITUDE * (phase * n as f32).sin(); STEREO.channels])
        .collect::<Vec<_>>();
    (0..(1 + EVENTS * period) * SECOND)
        .map(|_| encoder.encode_vec_float(&tone, PACKET_BYTES).unwrap())
        .collect()
}

fn receiver(hz: u32, packets: &[Vec<u8>]) -> impl FnMut(&mut Stream) + '_ {
    let mut decoder = Decoder::new(hz, Stereo).unwrap();
    let mut scratch = vec![0.0; hz as usize / SECOND * STEREO.channels];
    let mut resampler = AudioResampler::new(AudioResamplerConfig {
        input_rate: hz,
        output_rate: STEREO.hz,
        channels: STEREO.channels as u16,
    })
    .unwrap();
    move |stream| {
        let frames = decoder
            .decode_float(&packets[stream.sent], &mut scratch, false)
            .unwrap();
        assert_eq!(frames * STEREO.channels, scratch.len());
        if hz == STEREO.hz {
            stream.pcm.append_pcm(&scratch);
        } else {
            stream.pcm.append_pcm(&resampler.process(&scratch).unwrap());
        }
        stream.sent += 1;
    }
}

#[derive(Default)]
struct Gaps {
    consecutive: usize,
    longest: [usize; EVENTS],
    energy: [f64; EVENTS],
}

impl Gaps {
    fn observe(&mut self, event: usize, output: &[f32]) {
        const SILENT: f32 = 1e-7;
        for frame in output.chunks_exact(STEREO.channels) {
            if frame.iter().all(|v| v.abs() < SILENT) {
                self.consecutive += 1;
            } else {
                self.consecutive = 0;
            }
            self.longest[event] = self.longest[event].max(self.consecutive);
            self.energy[event] += f64::from(frame[0]).powi(2);
        }
    }

    fn milliseconds(self, period: usize) -> [usize; EVENTS] {
        const MIN_RMS: f64 = 0.2;
        for energy in self.energy {
            assert!((energy / (period * RATE) as f64).sqrt() > MIN_RMS);
        }
        self.longest
            .map(|frames| (frames * MILLIS + RATE / 2) / RATE)
    }
}

fn late_packets(
    frames: usize,
    (delay, period, early): (usize, usize, &[(usize, usize)]),
    mut submit: impl FnMut(&mut Stream),
) -> [usize; EVENTS] {
    let mut stream = callbacks(frames);
    let mut gaps = Gaps::default();
    let mut shifted = 0;
    assert_eq!(RATE % frames, 0);
    let duration = 1 + EVENTS * period;
    for tick in 0..duration * RATE / frames {
        let pos = tick * frames;
        let phase = pos * MILLIS / RATE % (period * MILLIS);
        if !(MILLIS..MILLIS + delay).contains(&phase) {
            let offset = (pos + frames).saturating_sub(RATE) % (period * RATE);
            let advance = early.iter().find(|p| p.0 == offset).map_or(0, |p| p.1);
            shifted += advance;
            let due = (pos + frames).div_ceil(PACKET) + advance;
            while stream.sent < due {
                submit(&mut stream);
            }
        }
        stream.consume();
        if pos >= RATE {
            gaps.observe((pos - RATE) / (period * RATE), &stream.output);
        }
    }
    assert_eq!(shifted, EVENTS * early.iter().map(|p| p.1).sum::<usize>());
    assert_eq!(stream.sent, duration * SECOND, "lost or duplicated packet");
    gaps.milliseconds(period)
}

#[test]
fn periodic_opus_delivery() {
    for hz in CODEC_RATES {
        for (delay, period, early) in DELIVERY_CASES {
            let packets = encode_tone(hz, period);
            let prefix = if early { "early_packet " } else { "" };
            for frames in CALLBACKS {
                let batches = if early { &[(RATE / 2, 1)][..] } else { &[] };
                let gaps = late_packets(frames, (delay, period, batches), receiver(hz, &packets));
                println!("issue534 {LABEL} {prefix}opus_hz={hz} frames={frames} delay_ms={delay} period_s={period} gaps_ms={gaps:?}");
                verify_gaps((delay, period, early), gaps);
            }
        }
    }
}

fn verify_gaps((delay, period, early): (usize, usize, bool), gaps: [usize; EVENTS]) {
    assert!(gaps[0] >= delay - BLOCK_MS);
    if LABEL == FIRST_FIX || (early && LABEL == PREVIOUS_FIX) {
        assert!(gaps[1..].iter().all(|&gap| gap >= BLOCK_MS));
    } else if LABEL == THRESHOLD_FIX && (delay, period, early) == LARGE_REPEATED_DELAY {
        assert!(gaps[1..].iter().all(|&gap| gap + HEADROOM_MS == gaps[0]));
    } else if !AFFECTED && (delay, period, early) == OVER_BUDGET {
        // After catch-up, the next late delivery can use only the retained audio.
        assert!(gaps[1..].iter().all(|&gap| gap + HEADROOM_MS <= gaps[0]));
    } else {
        assert!(gaps[1..].iter().all(|&gap| gap == 0));
    }
}
