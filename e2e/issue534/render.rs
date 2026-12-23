// Each 10 ms block carries a sequence number in the last output frame.
const BLOCK_MS: usize = 10;
const SECOND: usize = 1000 / BLOCK_MS;
const MARKER_SCALE: f32 = 65_536.0;
const RECOVERY_BLOCKS: usize = 2 * SECOND;
const MAX_LAG_MS: usize = 100;

#[derive(Clone, Copy)]
struct Format {
    hz: u32,
    channels: usize,
}

const STEREO: Format = Format {
    hz: 48_000,
    channels: 2,
};

struct Stream {
    pcm: AudioBuffer,
    writer: Writer,
    format: Format,
    input: Vec<f32>,
    output: Vec<f32>,
    sent: usize,
}

impl Stream {
    fn new(format: Format) -> Self {
        let mut pcm = AudioBuffer::default();
        pcm.resize(format.hz as usize, format.channels);
        let samples = format.hz as usize / SECOND * format.channels;
        Self {
            writer: open(&pcm, format),
            pcm,
            format,
            input: vec![0.0; samples],
            output: vec![0.0; samples],
            sent: 0,
        }
    }

    fn submit(&mut self) {
        self.sent += 1;
        let marker = self.sent as f32 / MARKER_SCALE;
        for frame in self.input.chunks_exact_mut(self.format.channels) {
            frame[0] = marker;
            if frame.len() == 2 {
                frame[1] = -marker;
            }
        }
        self.pcm.append_pcm(&self.input);
    }

    fn consume(&mut self) {
        self.writer.write_output(&mut self.output);
    }

    fn advance(&mut self, blocks: usize) {
        for _ in 0..blocks {
            self.submit();
            self.consume();
        }
    }

    fn lag_ms(&self) -> usize {
        let tail = &self.output[self.output.len() - self.format.channels..];
        if tail.len() == 2 {
            assert_eq!(tail[0], -tail[1], "stereo channels lost alignment");
        }
        let played = tail[0] * MARKER_SCALE;
        assert!(
            played >= 1.0 && played.fract() == 0.0,
            "invalid marker {played}"
        );
        (self.sent.checked_sub(played as usize).unwrap()) * BLOCK_MS
    }
}

fn check_longer_callback(stall: usize) {
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..stall {
        stream.submit();
    }
    // Keep sending full packets while the device requests one extra frame per callback.
    stream
        .output
        .resize(stream.input.len() + STEREO.channels, 0.0);
    stream.advance(RECOVERY_BLOCKS);
    let lag = stream.lag_ms();
    println!("issue534 {LABEL} extra_frame lag_after_2s_ms={lag}");
    assert_eq!(lag > MAX_LAG_MS, AFFECTED);
}

fn check_short_queue_after_jitter() {
    const INITIAL: usize = 110 / BLOCK_MS;
    const RETAINED: usize = 50 / BLOCK_MS;
    const STEADY: usize = 100 / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..INITIAL {
        stream.submit();
    }
    stream.advance(STEADY);
    for _ in RETAINED..INITIAL {
        stream.consume();
    }
    stream.advance(SECOND);
    let lag = stream.lag_ms();
    println!("issue534 {LABEL} short_queue lag_ms={lag}");
    assert_eq!(lag, RETAINED * BLOCK_MS);
    for remaining in (0..RETAINED).rev() {
        stream.consume();
        assert_eq!(stream.lag_ms(), remaining * BLOCK_MS);
    }
}

fn partial_restart_lag(first_ms: usize, deferred_ms: usize) -> usize {
    const DELAY: usize = 300 / BLOCK_MS;
    const REFILL_GAP: usize = 20 / BLOCK_MS;
    let first = first_ms / BLOCK_MS;
    let callback = first + 1;
    let deferred = deferred_ms / BLOCK_MS;
    let mut stream = Stream::new(STEREO);
    stream.advance(SECOND);
    for _ in 0..DELAY {
        stream.consume();
    }
    for _ in 0..first {
        stream.submit();
    }
    let samples = stream.output.len();
    stream.output.resize(callback * samples, 0.0);
    stream.consume();
    assert_ne!(stream.output[first * samples - 1], 0.0);
    assert_eq!(stream.output.last(), Some(&0.0));
    stream.output.resize(samples, 0.0);
    // Keep the same total audio when the backlog arrives in two batches.
    for _ in first + deferred..DELAY + callback {
        stream.submit();
    }
    stream.advance(REFILL_GAP);
    for _ in 0..deferred {
        stream.submit();
    }
    stream.advance(RECOVERY_BLOCKS - callback - REFILL_GAP);
    stream.lag_ms()
}

fn alternating_callback_silence(early: bool) -> usize {
    const HZ: usize = 44_100;
    const SIZES: [usize; 2] = [512, 64];
    // Offset the stall so the packet boundary falls between the unequal callbacks.
    const OFFSET_FRAMES: usize = 128;
    const START: usize = HZ + OFFSET_FRAMES;
    const PERIOD: usize = 3 * HZ;
    const DELAY: usize = HZ / 10;
    const EARLY_AT: usize = HZ / 2;
    const EVENTS: usize = 4;
    let mut stream = Stream::new(Format {
        hz: HZ as u32,
        channels: 1,
    });
    let mut silent = 0;
    let mut position = 0;
    let mut moved = 0;
    for size in SIZES.into_iter().cycle() {
        if position >= START + EVENTS * PERIOD {
            break;
        }
        let phase = position.saturating_sub(START) % PERIOD;
        if position < START || phase >= DELAY {
            let advance = usize::from(early && phase < EARLY_AT && phase + size >= EARLY_AT);
            let due = (position + size).div_ceil(HZ / SECOND) + advance;
            moved += advance;
            while stream.sent < due {
                stream.submit();
            }
        }
        stream.output.resize(size, 0.0);
        stream.consume();
        if position >= START + PERIOD {
            silent += stream.output.iter().filter(|&&x| x == 0.0).count();
        }
        position += size;
    }
    assert_eq!(moved, if early { EVENTS } else { 0 });
    assert_eq!(stream.sent, position.div_ceil(HZ / SECOND));
    silent
}

#[test]
fn playback_after_stall() {
    for &stall in STALLS_MS {
        let mut stream = Stream::new(STEREO);
        stream.advance(SECOND);
        assert_eq!(stream.lag_ms(), 0);
        for _ in 0..stall / BLOCK_MS {
            stream.submit();
        }
        stream.advance(RECOVERY_BLOCKS);
        let lag = stream.lag_ms();
        println!("issue534 {LABEL} stall_ms={stall} lag_after_2s_ms={lag}");
        if AFFECTED {
            assert_eq!(lag, stall, "did not reproduce the original backlog");
        } else {
            assert!(lag <= MAX_LAG_MS, "audio is still {lag} ms late");
        }
    }
}
