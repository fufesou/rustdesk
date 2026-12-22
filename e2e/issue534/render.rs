// Each 10 ms block carries a sequence number in the last output frame.
const BLOCK_MS: usize = 10;
const SECOND: usize = 1000 / BLOCK_MS;
const MARKER_SCALE: f32 = 65_536.0;
const RECOVERY_BLOCKS: usize = 2 * SECOND;
const MAX_LAG_MS: usize = 100;
const STALLS_MS: [usize; 3] = [100, 300, 1000];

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

#[test]
fn playback_after_stall() {
    for stall in STALLS_MS {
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
