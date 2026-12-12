use super::{cm, connect, listener_security_attributes, open_pipe, platform};
use crate::ipc::{Connection, ConnectionTmpl, Data};
use hbb_common::{
    tokio::{self, io::AsyncReadExt},
    ResultType,
};
use parity_tokio_ipc::{ConnectionClient, Endpoint, Incoming, SecurityAttributes};
use std::cell::{Cell, RefCell};

const DEADLINE_MS: u64 = 5_000;
const MARKER: &str = "pr119-private-marker";

thread_local! {
    static SERVER_PID: Cell<Option<u32>> = const { Cell::new(None) };
    static EXPECTED_ACCOUNT: RefCell<Option<String>> = const { RefCell::new(None) };
    static PROTECTED_MAIN_PATH: RefCell<Option<String>> = const { RefCell::new(None) };
}

pub(in crate::ipc) fn expected_account() -> Option<String> {
    EXPECTED_ACCOUNT.with(|account| account.borrow().clone())
}

pub(super) fn protected_main_path() -> Option<String> {
    PROTECTED_MAIN_PATH.with(|path| path.borrow().clone())
}

pub(super) fn private_main_owner(required_owner: Option<&str>) -> ResultType<Option<String>> {
    if protected_main_path().is_none() {
        return Ok(None);
    }
    assert_eq!(required_owner, Some(super::SYSTEM_SID));
    platform::current_process_user_sid_string().map(Some)
}

pub(super) fn simulated_server_pid() -> Option<u32> {
    SERVER_PID.with(Cell::get)
}

async fn send_marker(path: &str) -> ResultType<ConnectionTmpl<ConnectionClient>> {
    let mut client = ConnectionTmpl::new(connect(path, cm::POSTFIX).await?);
    client
        .send(&Data::ChatMessage {
            text: MARKER.to_owned(),
        })
        .await?;
    Ok(client)
}

#[tokio::test]
async fn cm_verifies_server_before_sending() -> ResultType<()> {
    // The unrelated process supplies an image for the executable lookup only.
    let mut unrelated = std::process::Command::new("powershell.exe")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Sleep -Seconds 15",
        ])
        .spawn()?;
    let result = check_cm_server(unrelated.id()).await;
    unrelated.kill()?;
    unrelated.wait()?;
    result
}

async fn check_cm_server(unrelated_pid: u32) -> ResultType<()> {
    let owner = platform::current_process_user_sid_string()?;
    let cases = [
        (true, None, None),
        (
            false,
            None,
            Some("IPC server grants untrusted users more than client access"),
        ),
        (
            true,
            Some(unrelated_pid),
            Some("Peer executable path mismatch"),
        ),
    ];
    for (valid_permissions, pid, expected_error) in cases {
        let attributes = if valid_permissions {
            cm::listener_security_attributes()?
        } else {
            SecurityAttributes::from_sddl(&format!("O:{owner}D:P(A;;GA;;;WD)"))?
        };
        let path = parity_tokio_ipc::dummy_endpoint();
        let mut endpoint = Endpoint::new(path.clone());
        endpoint.set_security_attributes(attributes);
        let mut incoming = endpoint.incoming()?;

        SERVER_PID.with(|value| value.set(pid));
        let result = hbb_common::timeout(DEADLINE_MS, send_marker(&path)).await;
        SERVER_PID.with(|value| value.set(None));
        let result = result?;
        let mut peer = hbb_common::timeout(DEADLINE_MS, incoming.next())
            .await?
            .expect("The private pipe did not accept the connection")?;
        if let Some(expected_error) = expected_error {
            let error = result
                .err()
                .expect("Accepted a pipe with an unexpected identity");
            assert!(error.to_string().starts_with(expected_error), "{error}");
            match hbb_common::timeout(DEADLINE_MS, peer.read(&mut [0])).await? {
                Ok(bytes) => assert_eq!(bytes, 0),
                Err(error) => assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe),
            }
        } else {
            let _client = result?;
            let frame = Connection::new(peer).next_timeout(DEADLINE_MS).await?;
            assert!(matches!(frame, Some(Data::ChatMessage { text }) if text == MARKER));
        }
    }
    Ok(())
}

fn private_main_pipe() -> ResultType<(String, Incoming)> {
    let path = parity_tokio_ipc::dummy_endpoint();
    let mut endpoint = Endpoint::new(path.clone());
    endpoint.set_security_attributes(listener_security_attributes()?);
    Ok((path, endpoint.incoming()?))
}

#[tokio::test]
async fn main_listener_enforces_the_expected_account() -> ResultType<()> {
    let account = platform::current_process_user_sid_string()?;
    const DIFFERENT_ACCOUNT: &str = "S-1-5-21-1-2-3-1000";
    for (expected, allowed) in [(account.as_str(), true), (DIFFERENT_ACCOUNT, false)] {
        let (path, incoming) = private_main_pipe()?;
        let mut client = ConnectionTmpl::new(open_pipe(&path)?);
        hbb_common::timeout(DEADLINE_MS, client.send(&Data::ControlledSessionCount(0))).await??;

        // Supply the session's expected SID and ordinary-token status on this test thread.
        EXPECTED_ACCOUNT.with(|account| account.replace(Some(expected.to_owned())));
        let listener = tokio::spawn(crate::ipc::start_with_listener("", incoming));
        let result = check_main_reply(client, allowed).await;
        listener.abort();
        EXPECTED_ACCOUNT.with(|account| account.replace(None));
        result?;
    }
    Ok(())
}

async fn check_main_reply(
    mut client: ConnectionTmpl<ConnectionClient>,
    allowed: bool,
) -> ResultType<()> {
    if allowed {
        let reply = client.next_timeout(DEADLINE_MS).await?;
        assert!(matches!(reply, Some(Data::ControlledSessionCount(0))));
    } else {
        let mut pipe = client.inner.into_inner();
        match hbb_common::timeout(DEADLINE_MS, pipe.read(&mut [0])).await? {
            Ok(bytes) => assert_eq!(bytes, 0),
            Err(error) => assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe),
        }
    }
    Ok(())
}

#[tokio::test]
async fn cm_checks_the_protected_main_pipe_pid() -> ResultType<()> {
    let actual = std::process::id();
    for expected in [actual, actual.wrapping_add(1)] {
        let (path, _incoming) = private_main_pipe()?;
        // The test account owns this private pipe. Check its real owner, DACL and kernel PID.
        PROTECTED_MAIN_PATH.with(|private| private.replace(Some(path)));
        let result = cm::verify_system_host(expected).await;
        PROTECTED_MAIN_PATH.with(|private| private.replace(None));
        if expected == actual {
            result?;
        } else {
            let error = result.expect_err("The CM accepted a different host PID");
            assert_eq!(
                error.to_string(),
                "Connection manager client is not the SYSTEM host"
            );
        }
    }
    Ok(())
}
