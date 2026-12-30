use base::{
    file_drop::{packet, Offer},
    message_proto::{file_drop::Union, CursorPosition, FileDrop, Message},
};
use hbb_common::{
    anyhow::{bail, ensure, Context},
    protobuf::Message as _,
    tcp::{FramedStream, TcpStreamTrait},
    tokio, ResultType,
};
use std::{env, path::Path};

const ID: u64 = 7;
const TIMEOUT_MS: u64 = 45_000;
const SCRIPTS: [&str; 2] = ["finder.swift", "x11.py"];

fn framed(io: impl TcpStreamTrait + Send + Sync + 'static) -> FramedStream {
    FramedStream::from(io, ([127, 0, 0, 1], 0).into())
}

async fn receive(io: &mut FramedStream) -> ResultType<Message> {
    let bytes = io.next_timeout(TIMEOUT_MS).await.context("No response")??;
    Ok(Message::parse_from_bytes(&bytes)?)
}

async fn next_drop(io: &mut FramedStream) -> ResultType<FileDrop> {
    let drop = receive(io).await?.take_file_drop();
    ensure!(drop.id == ID, "Unexpected drop ID");
    Ok(drop)
}

async fn control(mut stream: FramedStream, source: &Path, names: &[&str]) -> ResultType<usize> {
    let mut point = receive(&mut stream).await?;
    ensure!(point.has_cursor_position(), "Missing drop point");
    let CursorPosition { x, y, .. } = point.take_cursor_position();
    let paths = names
        .iter()
        .map(|n| source.join(n).to_string_lossy().into_owned())
        .collect();
    let (mut offer, start) = Offer::prepare(paths, x, y)?;
    stream.send(&packet(ID, Union::Start(start))).await?;
    let mut reads = 0;
    loop {
        match next_drop(&mut stream).await?.union {
            Some(Union::Read(r)) => {
                let data = offer.read(&r)?;
                reads += 1;
                stream.send(&packet(ID, Union::Data(data))).await?;
            }
            Some(Union::Done(true)) => return Ok(reads),
            Some(Union::Error(e)) => bail!("{e}"),
            _ => bail!("Unexpected drop response"),
        }
    }
}

#[cfg(windows)]
#[tokio::main(flavor = "current_thread")]
async fn main() -> ResultType<()> {
    use std::process::Stdio;
    let mut ssh = tokio::process::Command::new("ssh.exe")
        .args([
            "-T",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oUpdateHostKeys=no",
        ])
        .args(env::args_os().skip(1))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()?;
    let stream = framed(tokio::io::join(
        ssh.stdout.take().context("Missing child stdout")?,
        ssh.stdin.take().context("Missing child stdin")?,
    ));
    let source = Path::new("e2e/unix-drop").canonicalize()?;
    let reads = control(stream, &source, &SCRIPTS).await?;
    ensure!(ssh.wait().await?.success(), "Remote verification failed");
    ensure!(reads >= SCRIPTS.len(), "Not all files were requested");
    println!("Verified Windows file offer over SSH, {reads} reads");
    Ok(())
}

#[cfg(unix)]
mod desktop {
    use super::*;
    use clipboard::platform::file_drop::Target;
    use std::{fs, path::PathBuf, time::Duration};
    use tokio::sync::mpsc;

    const NESTED: &str = "bundle/résumé 测试.bin";
    const EMPTY: &str = "bundle/empty";
    const FILE: &str = "hello world.txt";
    const BYTES: usize = 2_097_201;
    const BLOCK: usize = 251;
    const TIMEOUT: Duration = Duration::from_millis(TIMEOUT_MS);
    const PIPE_SIZE: usize = 65536;

    async fn serve(mut stream: FramedStream, point: CursorPosition, mode: &str) -> ResultType<()> {
        let mut msg = Message::new();
        msg.set_cursor_position(point);
        stream.send(&msg).await?;
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut target = Target::default();
        loop {
            let tx = tx.clone();
            target.receive(
                next_drop(&mut stream).await?,
                Box::new(move |m| {
                    tx.send(m)?;
                    Ok(())
                }),
            )?;
            let mut reply = tokio::time::timeout(TIMEOUT, rx.recv())
                .await?
                .context("No reply")?;
            if mode == "revoke" && reply.file_drop().has_read() {
                target.cancel();
                reply = tokio::time::timeout(TIMEOUT, rx.recv())
                    .await?
                    .context("No cancellation")?;
                ensure!(
                    reply.file_drop().error() == "File drop cancelled",
                    "Unexpected cancellation"
                );
            }
            stream.send(&reply).await?;
            if !reply.file_drop().has_read() {
                return Ok(());
            }
        }
    }

    fn check_error(target: &Path, mode: &str, error: &str) -> ResultType<()> {
        match mode {
            "revoke" => {
                ensure!(
                    error == "File drop cancelled",
                    "Unexpected cancellation: {error}"
                );
                if target.join(NESTED).try_exists()? {
                    ensure!(cfg!(target_os = "linux"), "Published incomplete file");
                    ensure!(fs::metadata(target.join(NESTED))?.len() == 0, "Leaked data");
                    eprintln!("Nautilus created a zero-byte placeholder");
                }
            }
            "reject" => {
                ensure!(
                    error.starts_with("Drop files onto a "),
                    "Unexpected rejection: {error}"
                );
                ensure!(
                    fs::read_dir(target)?.next().is_none(),
                    "Unexpected destination files"
                );
            }
            _ => bail!("Transfer failed: {error}"),
        }
        eprintln!("Verified {mode}: {error}");
        Ok(())
    }

    fn check_files(target: &Path, mode: &str, reads: usize) -> ResultType<()> {
        let source = target.with_extension("source");
        let check = |from: &str, to: &str| -> ResultType<()> {
            ensure!(
                fs::read(target.join(to))? == fs::read(source.join(from))?,
                "Data mismatch for {to}"
            );
            Ok(())
        };
        match mode {
            "empty" => check(FILE, FILE)?,
            "directory" => ensure!(target.join("empty").is_dir(), "Missing empty folder"),
            "single" => check(NESTED, "résumé 测试.bin")?,
            "copy" => {
                check(NESTED, NESTED)?;
                check(FILE, FILE)?;
                ensure!(target.join(EMPTY).is_dir(), "Missing nested empty folder");
            }
            _ => bail!("Unexpected success in {mode}"),
        }
        if mode == "directory" || mode == "empty" {
            ensure!(reads == 0, "Unexpected data requests");
        } else {
            ensure!(reads > 1, "Expected multiple reads");
            ensure!(
                fs::metadata(source.join(NESTED))?.len() == BYTES as u64,
                "Wrong size"
            );
        }
        eprintln!("Verified {mode}, {reads} reads");
        Ok(())
    }

    async fn exercise() -> ResultType<()> {
        let mut args = env::args().skip(1);
        let point = CursorPosition {
            x: args.next().context("x")?.parse()?,
            y: args.next().context("y")?.parse()?,
            ..Default::default()
        };
        let target = PathBuf::from(args.next().context("root")?);
        let mode = args.next().context("mode")?;
        if mode == "remote" {
            let io = tokio::io::join(tokio::io::stdin(), tokio::io::stdout());
            serve(framed(io), point, &mode).await?;
            for script in SCRIPTS {
                let expected = fs::read(Path::new("e2e/unix-drop").join(script))?;
                ensure!(
                    fs::read(target.join(script))? == expected,
                    "Wrong bytes: {script}"
                );
                eprintln!("Verified {script}, {} bytes", expected.len());
            }
            return Ok(());
        }
        let source = target.with_extension("source");
        fs::create_dir_all(source.join(EMPTY))?;
        let contents: Vec<u8> = (0..BYTES).map(|i| (i % BLOCK) as u8).collect();
        fs::write(source.join(NESTED), &contents)?;
        fs::write(source.join(FILE), b"")?;
        let names: &[&str] = match mode.as_str() {
            "empty" => &[FILE],
            "directory" => &[EMPTY],
            "single" => &[NESTED],
            _ => &["bundle", FILE],
        };
        let (left, right) = tokio::io::duplex(PIPE_SIZE);
        let (result, sent) = tokio::join!(
            serve(framed(left), point, &mode),
            control(framed(right), &source, names)
        );
        result?;
        ensure!(fs::read(source.join(NESTED))? == contents, "Source changed");
        match sent {
            Ok(reads) => check_files(&target, &mode, reads),
            Err(error) => check_error(&target, &mode, &error.to_string()),
        }
    }

    pub fn run() -> ResultType<()> {
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?
            .block_on(exercise())
    }
}

#[cfg(target_os = "linux")]
fn main() -> ResultType<()> {
    desktop::run()
}

#[cfg(target_os = "macos")]
fn main() {
    use objc2::{
        class, msg_send,
        runtime::{AnyObject, Bool},
    };
    unsafe {
        let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
        let _: Bool = msg_send![app, setActivationPolicy:1isize];
        std::thread::spawn(|| {
            if let Err(error) = desktop::run() {
                eprintln!("{error:#}");
                std::process::exit(1);
            }
            std::process::exit(0);
        });
        let _: () = msg_send![app, run];
    }
}
