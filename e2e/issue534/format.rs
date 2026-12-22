#[test]
fn issue534_format_change_starts_on_the_new_audio() {
    check_fresh_audio(INPUT_RATE, MONO_CHANNELS);
}

#[test]
fn issue534_resubscription_with_the_same_format_clears_stale_audio() {
    check_fresh_audio(OUTPUT_RATE, CHANNELS);
}

fn check_fresh_audio(previous_rate: u32, channels: u16) {
    const BACKLOG_PACKETS: usize = 30;
    let (mut handler, previous_dropped) = active_handler(previous_rate);
    let packet = audio_frame();
    for _ in 0..BACKLOG_PACKETS {
        handler.handle_frame(packet.clone());
    }
    handler.handle_format_with_start(format(OUTPUT_RATE, channels), |candidate, f| {
        candidate.sample_rate = (f.sample_rate, OUTPUT_RATE);
        candidate.device_channel = channels;
        candidate
            .audio_buffer
            .resize(OUTPUT_RATE as _, channels as _);
        candidate.audio_stream = Some(Box::new(TrackedAudioStream(Default::default())));
        candidate
            .playback_status
            .ready
            .store(true, Ordering::Release);
        Ok(())
    });
    assert!(previous_dropped.load(Ordering::Acquire));
    assert!(
        drain_audio(&handler).is_empty(),
        "old stereo PCM carried over"
    );
    handler.handle_frame(packet);
    let output = drain_audio(&handler);
    let packet_samples = OUTPUT_RATE as usize / PACKETS_PER_SECOND * usize::from(channels);
    assert_eq!(output.len(), packet_samples);
    assert!(output.iter().any(|value| value.abs() > 0.01));
}
