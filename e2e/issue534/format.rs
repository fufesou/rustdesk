#[test]
fn issue534_format_change_starts_on_the_new_audio() {
    const BACKLOG_PACKETS: usize = 30;
    let (mut handler, previous_dropped) = active_handler(INPUT_RATE);
    let packet = audio_frame();
    for _ in 0..BACKLOG_PACKETS {
        handler.handle_frame(packet.clone());
    }
    handler.handle_format_with_start(format(OUTPUT_RATE, MONO_CHANNELS), |candidate, f| {
        candidate.sample_rate = (f.sample_rate, OUTPUT_RATE);
        candidate.device_channel = MONO_CHANNELS;
        candidate
            .audio_buffer
            .resize(OUTPUT_RATE as _, MONO_CHANNELS as _);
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
    assert_eq!(output.len(), OUTPUT_RATE as usize / PACKETS_PER_SECOND);
    assert!(output.iter().any(|value| value.abs() > 0.01));
}
