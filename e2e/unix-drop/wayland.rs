// Compiled into input_service only on the Linux desktop test runner.
#[cfg(test)]
#[tokio::test]
async fn wayland_inbound() -> ResultType<()> {
    use base::{
        file_drop::{packet, Offer},
        message_proto::file_drop::Union,
    };
    use clipboard::platform::file_drop::Target;
    use hbb_common::anyhow::ensure;

    const POINT: (i32, i32) = (530, 405);
    const ID: u64 = 7;
    const TIMEOUT: Duration = Duration::from_secs(15);

    ensure!(std::env::var("WAYLAND_DISPLAY")? == "wayland-lab");
    ensure!(
        !crate::platform::linux::is_x11(),
        "Expected a Wayland login"
    );
    // XTest drives Mutter's private outer display. Both applications use native Wayland.
    let mut mouse = Enigo::new();
    mouse.set_is_x11(true);
    ENIGO.lock().unwrap().set_custom_mouse(Box::new(mouse));

    let source = std::path::PathBuf::from(std::env::var("DROP_SOURCE")?);
    let paths = ["bundle", "hello world.txt"].map(|s| source.join(s).display().to_string());
    let (mut offer, start) = Offer::prepare(paths.to_vec(), POINT.0, POINT.1)?;
    let mut request = packet(ID, Union::Start(start));
    let mut target = Target::default();
    target.wayland_drop = Some(wayland_drop::drop_files);
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let mut reads = 0;
    loop {
        let tx = tx.clone();
        target.receive(
            request.take_file_drop(),
            Box::new(move |msg| {
                tx.send(msg)?;
                Ok(())
            }),
        )?;
        let mut next = tokio::time::timeout(TIMEOUT, rx.recv())
            .await?
            .context("No reply")?;
        match next.take_file_drop().union {
            Some(Union::Read(r)) => {
                request = packet(ID, Union::Data(offer.read(&r)?));
                reads += 1;
            }
            Some(Union::Done(true)) if reads > 1 => break,
            Some(Union::Error(error)) => bail!("{error}"),
            _ => bail!("Unexpected Wayland transfer result"),
        }
    }
    eprintln!("Verified {reads} Wayland file reads");
    Ok(())
}
