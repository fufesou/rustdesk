use super::{cm, connect, platform};
use crate::ipc::{Connection, ConnectionTmpl, Data};
use hbb_common::{
    tokio::{self, io::AsyncReadExt},
    ResultType,
};
use parity_tokio_ipc::{ConnectionClient, Endpoint, SecurityAttributes};
use std::cell::Cell;

const DEADLINE_MS: u64 = 5_000;
const MARKER: &str = "pr119-private-marker";

thread_local! {
    static SERVER_PID: Cell<Option<u32>> = const { Cell::new(None) };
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
