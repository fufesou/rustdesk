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
        ADDRESS.with(|address| address.replace(Some(path.clone())));
        Ok((Self(path), listener))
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

#[cfg(target_os = "macos")]
#[test]
fn url_rejects_other_executable_before_sending() -> ResultType<()> {
    // Only the PID observation is simulated. The unrelated process never handles IPC.
    let mut unrelated = std::process::Command::new("/bin/sleep").arg("10").spawn()?;
    let result = check_url_handoff(unrelated.id());
    unrelated.kill()?;
    unrelated.wait()?;
    result
}

#[cfg(target_os = "macos")]
fn check_url_handoff(unrelated_pid: u32) -> ResultType<()> {
    use std::{io::Read, time::Duration};

    for pid in [None, Some(unrelated_pid)] {
        let (_address, listener) = PrivateAddress::bind()?;
        URL_PID.with(|value| value.set(pid));
        let result = crate::ipc::send_url_scheme(format!("rustdesk://{MARKER}"));
        URL_PID.with(|value| value.set(None));
        if pid.is_none() {
            result?;
        } else {
            let error = result.expect_err("Accepted the simulated mismatched executable");
            assert!(error
                .to_string()
                .starts_with("Peer executable path mismatch"));
        }
        listener.set_nonblocking(true)?;
        let (mut peer, _) = listener.accept()?;
        peer.set_nonblocking(false)?;
        peer.set_read_timeout(Some(Duration::from_millis(DEADLINE_MS)))?;
        let mut data = Vec::new();
        peer.read_to_end(&mut data)?;
        if pid.is_none() {
            assert_marker(&data);
        } else {
            assert!(data.is_empty());
        }
    }
    Ok(())
}
