use hbb_common::{
    anyhow::ensure,
    config::{Config, APP_NAME},
    ResultType,
};
use librustdesk::{
    input_service::{setup_uinput, update_mouse_resolution, TemporaryMouseMoveHandle},
    ipc::{ConnectionTmpl, Data, DataMouse},
};
use std::{
    env,
    io::{ErrorKind, Write},
    os::unix::net::UnixStream as LocalStream,
    path::Path,
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};
use tokio::{
    io::AsyncReadExt,
    net::{UnixListener, UnixStream},
    runtime::{Builder, Runtime},
    sync::oneshot,
    time::{sleep, timeout},
};

const INITIAL: (i32, i32) = (1920, 1080);
const UPDATED: (i32, i32) = (2560, 1440);
const WAIT: Duration = Duration::from_secs(3);
const RELEASE_DELAY: Duration = Duration::from_millis(500);
const CHECK_BLOCKED: Duration = Duration::from_millis(100);
const MOVE: (i32, i32) = (37, 53);
type Peer = ConnectionTmpl<UnixStream>;

fn listen(device: &str) -> ResultType<UnixListener> {
    let path = Config::ipc_path(&format!("_uinput_{device}"));
    ensure!(Path::new(&path).parent() == Some(Path::new(&env::var("TEST_SOCKET_DIR")?)));
    Ok(UnixListener::bind(path)?)
}

async fn control(listener: &UnixListener, respond: bool) -> ResultType<()> {
    let mut peer = Peer::new(listener.accept().await?.0);
    ensure!(matches!(peer.next().await?, Some(Data::Control(_))));
    if respond {
        peer.send(&Data::Empty).await?;
    } else {
        ensure!(
            peer.next().await.is_err(),
            "expected timeout to close control IPC"
        );
    }
    Ok(())
}

async fn initialize(listener: &UnixListener) -> ResultType<()> {
    let (result, reply) = tokio::join!(
        setup_uinput(0, INITIAL.0, 0, INITIAL.1),
        control(listener, true)
    );
    reply?;
    result
}

fn missing(result: ResultType<()>) -> ResultType<()> {
    let error = result.unwrap_err().downcast::<std::io::Error>()?;
    ensure!(error.kind() == ErrorKind::NotFound, "{error}");
    println!("Returned original IPC error: {:?}", error.kind());
    Ok(())
}

async fn startup(case: &str) -> ResultType<Option<(UnixListener, UnixStream, Peer)>> {
    if case == "control-missing" {
        missing(setup_uinput(0, INITIAL.0, 0, INITIAL.1).await)?;
        return Ok(None);
    }
    let service = listen("control")?;
    if case == "keyboard-missing" {
        missing(initialize(&service).await)?;
        return Ok(None);
    }
    let keyboard = listen("keyboard")?;
    if case == "mouse-missing" {
        eprintln!("Control and keyboard listening, mouse missing");
        missing(initialize(&service).await)?;
        let (mut abandoned, _) = keyboard.accept().await?;
        ensure!(abandoned.read(&mut [0]).await? == 0);
        println!("Keyboard peer received EOF, retrying in the same process");
    }
    let mouse = listen("mouse")?;
    initialize(&service).await?;
    let keys = keyboard.accept().await?.0;
    let peer = Peer::new(mouse.accept().await?.0);
    println!("Keyboard and mouse connected");
    Ok(Some((service, keys, peer)))
}

// Measure the runner's Unix send queue using the exact small movement frame size.
fn queue_capacity() -> ResultType<usize> {
    let (mut writer, _reader) = LocalStream::pair()?;
    writer.set_nonblocking(true)?;
    let data = Data::Mouse(DataMouse::MoveTo(MOVE.0, MOVE.1));
    let mut frame = serde_json::to_vec(&data)?;
    ensure!(frame.len() <= 0x3f);
    frame.insert(0, (frame.len() << 2) as u8);
    let mut count = 0;
    loop {
        match writer.write(&frame) {
            Ok(bytes) => {
                ensure!(bytes == frame.len());
                count += 1;
            }
            Err(error) if error.kind() == ErrorKind::WouldBlock => return Ok(count),
            Err(error) => return Err(error.into()),
        }
    }
}

fn moves(count: usize) {
    let mover = TemporaryMouseMoveHandle::new();
    for _ in 0..count {
        mover.move_mouse_to(MOVE.0, MOVE.1);
    }
    // The handle joins its input thread on drop.
}

async fn receive_moves(peer: &mut Peer, count: usize) -> ResultType<()> {
    for _ in 0..count {
        let expected = matches!(peer.next().await?,
            Some(Data::Mouse(DataMouse::MoveTo(x, y))) if (x, y) == MOVE);
        ensure!(expected, "missing movement at the mouse endpoint");
    }
    Ok(())
}

async fn receive_refresh(peer: &mut Peer, respond: bool) -> ResultType<()> {
    ensure!(matches!(
        peer.next().await?,
        Some(Data::Mouse(DataMouse::Refresh))
    ));
    if respond {
        peer.send(&Data::Empty).await?;
    }
    Ok(())
}

async fn update() -> ResultType<()> {
    update_mouse_resolution(0, UPDATED.0, 0, UPDATED.1).await
}

// Match the non-DRM display poll's current-thread runtime and measure past its drop.
fn poll(case: &str, release: oneshot::Sender<()>) -> ResultType<()> {
    let rt = Builder::new_current_thread().enable_all().build()?;
    let start = Instant::now();
    let result = rt.block_on(async { timeout(WAIT, update()).await });
    let waited = start.elapsed();
    let stalled = matches!(case, "write" | "lock");
    if stalled {
        release.send(()).expect("reader exited before release");
    }
    drop(rt);
    let shutdown = start.elapsed() - waited;
    println!("Await {waited:?}, runtime shutdown {shutdown:?}");
    match case {
        "write" | "lock" => {
            ensure!(result.is_err(), "expected the outer timeout");
            ensure!(shutdown >= RELEASE_DELAY, "unexpected shutdown timing");
            println!("KNOWN LIMIT: shutdown waited for the blocked refresh");
        }
        "control-timeout" => ensure!(result.is_err() && shutdown < WAIT),
        "no-ack" => ensure!(result?
            .unwrap_err()
            .to_string()
            .contains("mouse refresh timeout")),
        "disconnect" => ensure!(result?.is_err(), "the closed mouse must report an error"),
        _ => result??,
    }
    Ok(())
}

async fn reader(
    case: String,
    mut peer: Peer,
    gate: (usize, oneshot::Receiver<()>),
) -> ResultType<Peer> {
    if matches!(case.as_str(), "write" | "lock") {
        gate.1.await?;
        sleep(RELEASE_DELAY).await;
        receive_moves(&mut peer, gate.0).await?;
    }
    if case != "control-timeout" {
        receive_refresh(&mut peer, case != "no-ack").await?;
    }
    Ok(peer)
}

fn exercise(server: &Runtime, service: UnixListener, peer: Peer) -> ResultType<()> {
    let case = env::args().nth(1).unwrap();
    moves(1);
    let mut peer = peer;
    server.block_on(receive_moves(&mut peer, 1))?;
    let mut count = 0;
    if matches!(case.as_str(), "write" | "lock") {
        count = queue_capacity()?;
        println!("Filling the send queue with {count} movements");
        moves(count);
    }
    let worker = if case == "lock" {
        count += 1;
        let (tx, rx) = mpsc::channel();
        let handle = thread::spawn(move || {
            moves(1);
            tx.send(()).unwrap();
        });
        ensure!(rx.recv_timeout(CHECK_BLOCKED) == Err(mpsc::RecvTimeoutError::Timeout));
        Some((handle, rx))
    } else {
        None
    };
    let (resume, gate) = oneshot::channel();
    let receiver = server.spawn(reader(case.clone(), peer, (count, gate)));
    let respond = case != "control-timeout";
    let controller = server.spawn(async move {
        control(&service, respond).await?;
        Ok::<_, hbb_common::anyhow::Error>(service)
    });
    poll(&case, resume)?;
    let mut peer = server.block_on(receiver)??;
    let service = server.block_on(controller)??;
    if let Some((handle, rx)) = worker {
        rx.recv()?;
        handle.join().unwrap();
    }
    server.block_on(async {
        tokio::try_join!(
            control(&service, true),
            receive_refresh(&mut peer, true),
            update()
        )?;
        Ok::<_, hbb_common::anyhow::Error>(())
    })?;
    println!("A subsequent refresh was acknowledged");
    Ok(())
}

fn main() -> ResultType<()> {
    let case = env::args().nth(1).unwrap();
    let directory = env::var("TEST_SOCKET_DIR")?;
    let name = directory
        .strip_prefix("/tmp/")
        .unwrap()
        .strip_suffix("-service")
        .unwrap();
    ensure!(name.starts_with("pr120-") && !name.contains('/'));
    // Each case runs in a separate process and uses only its own temporary sockets.
    *APP_NAME.write().unwrap() = name.into();
    ensure!(cfg!(panic = "abort"));
    let server = Runtime::new()?;
    if let Some((service, _keyboard, peer)) = server.block_on(startup(&case))? {
        if case == "disconnect" {
            drop(peer);
            let reply = server.spawn(async move { control(&service, true).await });
            poll(&case, oneshot::channel().0)?;
            server.block_on(reply)??;
        } else {
            exercise(&server, service, peer)?;
        }
    }
    drop(server);
    println!("PASS {case}");
    Ok(())
}
