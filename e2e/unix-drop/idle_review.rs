#[cfg(test)]
mod idle_review {
    use base::{
        file_drop::{packet, Offer},
        message_proto::{file_drop::Union, Message},
    };
    use clipboard::platform::file_drop::Target;
    use hbb_common::{
        anyhow::{bail, ensure, Context},
        tokio::{self, io::AsyncBufReadExt, sync::mpsc, time::timeout},
        ResultType,
    };
    use std::{
        env,
        path::Path,
        time::{Duration, Instant},
    };

    const RESPONSE: Duration = Duration::from_secs(36);
    const RETRY_AFTER: Duration = Duration::from_secs(1);
    type Events = mpsc::UnboundedReceiver<Message>;

    fn offer(target: &mut Target, path: &Path, point: (i32, i32)) -> ResultType<(Offer, Events)> {
        let (source, start) = Offer::prepare(vec![path.display().to_string()], point.0, point.1)?;
        let (tx, rx) = mpsc::unbounded_channel();
        let id = if path.ends_with("conflict.txt") { 1 } else { 2 };
        target.receive(
            packet(id, Union::Start(start)).take_file_drop(),
            Box::new(move |msg| {
                tx.send(msg)?;
                Ok(())
            }),
        )?;
        Ok((source, rx))
    }

    #[tokio::test]
    async fn cancel_waiting_drop() -> ResultType<()> {
        ensure!(env::var("GITHUB_ACTIONS")? == "true");
        let root = std::path::PathBuf::from(env::var("HOME")?);
        ensure!(root.starts_with(env::var("RUNNER_TEMP")?));
        let mut input = tokio::io::BufReader::new(tokio::io::stdin()).lines();
        let line = input.next_line().await?.context("Missing drop point")?;
        let (x, y) = line.split_once(' ').context("Invalid drop point")?;
        let point = (x.parse()?, y.parse()?);
        let mut target = Target::default();
        let (_source, mut events) = offer(&mut target, &root.join("conflict.txt"), point)?;
        ensure!(input.next_line().await?.as_deref() == Some("cancel"));
        ensure!(
            events.is_empty(),
            "Transfer already advanced past the prompt"
        );
        let start = Instant::now();
        target.cancel();
        let result = match timeout(RETRY_AFTER, events.recv()).await {
            Ok(message) => message.context("No cancellation reply")?,
            Err(_) => {
                let (_next, mut retry) = offer(&mut target, &root.join("retry.txt"), point)?;
                let reply = timeout(RESPONSE, retry.recv())
                    .await?
                    .context("No retry reply")?;
                eprintln!(
                    "Idle retry after {:?}: {}",
                    start.elapsed(),
                    reply.file_drop().error()
                );
                ensure!(
                    reply.file_drop().has_error(),
                    "Unexpected reply during prompt"
                );
                timeout(RESPONSE, events.recv())
                    .await?
                    .context("No idle reply")?
            }
        };
        let error = result.file_drop().error();
        eprintln!("Idle cancellation after {:?}: {error}", start.elapsed());
        if error != "File drop cancelled" || start.elapsed() >= RETRY_AFTER {
            bail!("Idle drop was not cancelled promptly");
        }
        Ok(())
    }
}
