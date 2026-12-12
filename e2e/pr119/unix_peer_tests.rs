use super::{verified_main, ResultType};
use crate::ipc::Data;
use hbb_common::tokio::{self, io::AsyncReadExt, net::UnixListener};
use std::cell::RefCell;

const DEADLINE_MS: u64 = 5_000;
const MARKER: &str = "pr119-private-marker";

thread_local! {
    static ADDRESS: RefCell<Option<String>> = const { RefCell::new(None) };
    #[cfg(target_os = "macos")]
    static URL_PID: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
}

pub(in crate::ipc) fn private_address() -> Option<String> {
    ADDRESS.with(|address| address.borrow().clone())
}

#[cfg(target_os = "macos")]
pub(in crate::ipc) fn simulated_url_pid() -> Option<u32> {
    URL_PID.with(std::cell::Cell::get)
}

struct PrivateAddress(String);

impl PrivateAddress {
    fn bind() -> ResultType<(Self, std::os::unix::net::UnixListener)> {
        let path = parity_tokio_ipc::dummy_endpoint();
        let listener = std::os::unix::net::UnixListener::bind(&path)?;
        Ok((Self::register(path), listener))
    }

    fn register(path: String) -> Self {
        ADDRESS.with(|address| address.replace(Some(path.clone())));
        Self(path)
    }
}

impl Drop for PrivateAddress {
    fn drop(&mut self) {
        ADDRESS.with(|address| address.replace(None));
        let _ = std::fs::remove_file(&self.0);
    }
}

fn test_listener() -> ResultType<(PrivateAddress, UnixListener)> {
    let (address, listener) = PrivateAddress::bind()?;
    listener.set_nonblocking(true)?;
    Ok((address, UnixListener::from_std(listener)?))
}

async fn received(listener: UnixListener) -> ResultType<Vec<u8>> {
    let (mut peer, _) = hbb_common::timeout(DEADLINE_MS, listener.accept()).await??;
    let mut data = Vec::new();
    hbb_common::timeout(DEADLINE_MS, peer.read_to_end(&mut data)).await??;
    Ok(data)
}

fn test_message() -> Data {
    Data::ChatMessage {
        text: MARKER.to_owned(),
    }
}

fn assert_marker(data: &[u8]) {
    assert!(data
        .windows(MARKER.len())
        .any(|bytes| bytes == MARKER.as_bytes()));
}

#[tokio::test]
async fn main_rejects_wrong_uid_before_sending() -> ResultType<()> {
    let uid = unsafe { hbb_common::libc::geteuid() };
    let other_uid = if uid == 0 { 1 } else { 0 };
    for expected_uid in [uid, other_uid] {
        let (_address, listener) = test_listener()?;
        let result = async {
            let mut client = verified_main(DEADLINE_MS, expected_uid).await?;
            client.send(&test_message()).await
        }
        .await;
        if expected_uid == uid {
            result?;
            assert_marker(&received(listener).await?);
        } else {
            let error = result.expect_err("Accepted a connection with an unexpected UID");
            assert_eq!(error.to_string(), "Unexpected main IPC server UID");
            assert!(received(listener).await?.is_empty());
        }
    }
    Ok(())
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn main_rejects_a_different_executable() -> ResultType<()> {
    use std::process::Stdio;
    use tokio::{
        io::{AsyncBufReadExt, BufReader},
        process::Command,
    };

    // A private session bus supplies a same-UID listener from a different executable.
    let address = PrivateAddress::register(parity_tokio_ipc::dummy_endpoint());
    let mut bus = Command::new("dbus-daemon")
        .args(["--session", "--nofork", "--print-address=1"])
        .arg(format!("--address=unix:path={}", address.0))
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .expect("could not start the private dbus-daemon test listener");
    let mut lines = BufReader::new(bus.stdout.take().unwrap()).lines();
    let ready = hbb_common::timeout(DEADLINE_MS, lines.next_line()).await??;
    assert!(
        ready.is_some(),
        "Private session bus exited before listening"
    );
    let result = crate::ipc::connect(DEADLINE_MS, "").await;
    let live = crate::ipc::ipc_fs::probe_existing_listener("").await;
    bus.kill().await?;
    let error = result
        .err()
        .expect("main IPC accepted a different executable");
    assert!(
        error.to_string().contains("different executable"),
        "{error:#}"
    );
    assert!(live, "A live main socket was mistaken for a stale one");
    assert!(!crate::ipc::ipc_fs::probe_existing_listener("").await);
    Ok(())
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn uinput_rejects_non_root_before_sending() -> ResultType<()> {
    assert_ne!(
        unsafe { hbb_common::libc::geteuid() },
        0,
        "The runner must be unprivileged"
    );
    for postfix in [
        "_test",
        "_uinput_keyboard",
        "_uinput_mouse",
        "_uinput_control",
    ] {
        let (_address, listener) = test_listener()?;
        let result = async {
            let mut client = crate::ipc::connect(DEADLINE_MS, postfix).await?;
            client.send(&test_message()).await
        }
        .await;
        if postfix == "_test" {
            result?;
            assert_marker(&received(listener).await?);
        } else {
            let error = result.expect_err("Accepted a non-root test peer for uinput");
            assert_eq!(error.to_string(), "Unix IPC service peer is not root");
            assert!(received(listener).await?.is_empty());
        }
    }
    Ok(())
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn main_ipc_reports_an_active_terminal() -> ResultType<()> {
    use crate::{
        ipc,
        server::{ConnInner, E2eTerminalService as _},
        terminal_service,
    };

    let path = parity_tokio_ipc::dummy_endpoint();
    let incoming = parity_tokio_ipc::Endpoint::new(path.clone()).incoming()?;
    let _address = PrivateAddress::register(path.clone());
    let listener = tokio::spawn(ipc::start_with_listener("", incoming));
    let initial_count = query_terminal_count(path.clone()).await?;
    assert_eq!(initial_count, 0);

    let id = terminal_service::generate_service_id();
    let service = terminal_service::new(id.clone(), false, None);
    service.on_subscribe(ConnInner::new(1, None, None));
    let result = check_active_terminal(id, path).await;
    service.join();
    listener.abort();
    result
}

#[cfg(target_os = "linux")]
async fn check_active_terminal(id: String, path: String) -> ResultType<()> {
    use base::message_proto::{CloseTerminal, OpenTerminal, TerminalAction};

    const TERMINAL_ID: i32 = 1;
    const ROWS: u32 = 24;
    const COLUMNS: u32 = 80;
    let mut terminal = crate::terminal_service::TerminalServiceProxy::new(id, None, None);
    let mut action = TerminalAction::new();
    action.set_open(OpenTerminal {
        terminal_id: TERMINAL_ID,
        rows: ROWS,
        cols: COLUMNS,
        ..Default::default()
    });
    let reply = terminal
        .handle_action(&action)?
        .expect("The terminal open action returned no reply");
    assert!(
        reply.opened().success && reply.opened().pid > 0,
        "{reply:?}"
    );

    let count = query_terminal_count(path).await;
    action.set_close(CloseTerminal {
        terminal_id: TERMINAL_ID,
        ..Default::default()
    });
    terminal.handle_action(&action)?;
    assert_eq!(count?, 1);
    Ok(())
}

#[cfg(target_os = "linux")]
async fn query_terminal_count(path: String) -> ResultType<usize> {
    tokio::task::spawn_blocking(move || {
        ADDRESS.with(|value| value.replace(Some(path)));
        let count = crate::ipc::get_terminal_session_count();
        ADDRESS.with(|value| value.replace(None));
        count
    })
    .await?
}

#[cfg(target_os = "macos")]
#[tokio::test]
async fn url_rejects_other_executable_before_sending() -> ResultType<()> {
    use hbb_common::anyhow::Context;

    // Only the PID observation is simulated. The unrelated process never handles IPC.
    let unrelated = tokio::process::Command::new("/bin/sleep")
        .arg("10")
        .kill_on_drop(true)
        .spawn()
        .context("Start the process used for the URL executable lookup")?;
    let pid = unrelated.id().context("Resolve the unrelated process ID")?;
    check_url_handoff(pid).await
}

#[cfg(target_os = "macos")]
async fn check_url_handoff(unrelated_pid: u32) -> ResultType<()> {
    use hbb_common::anyhow::Context;

    for pid in [None, Some(unrelated_pid)] {
        let (address, listener) = test_listener().context("Bind the private URL socket")?;
        let path = address.0.clone();
        // The synchronous URL entry owns its runtime and needs a separate thread.
        let result = tokio::task::spawn_blocking(move || {
            ADDRESS.with(|value| value.replace(Some(path)));
            URL_PID.with(|value| value.set(pid));
            let result = crate::ipc::send_url_scheme(format!("rustdesk://{MARKER}"));
            URL_PID.with(|value| value.set(None));
            ADDRESS.with(|value| value.replace(None));
            result
        })
        .await
        .context("Run the URL handoff")?;
        if pid.is_none() {
            result.context("Send a URL to the matching private peer")?;
        } else {
            let error = result.expect_err("Accepted the simulated mismatched executable");
            assert!(
                error
                    .to_string()
                    .starts_with("Peer executable path mismatch"),
                "{error}"
            );
        }
        let data = received(listener)
            .await
            .context("Read from the private URL socket")?;
        if pid.is_none() {
            assert_marker(&data);
        } else {
            assert!(data.is_empty());
        }
    }
    Ok(())
}
