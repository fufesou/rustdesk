use super::{cm, connect, platform};
use crate::ipc::{Connection, ConnectionTmpl, Data};
use hbb_common::{
    tokio::{self, io::AsyncReadExt},
    ResultType,
};
use parity_tokio_ipc::{ConnectionClient, Endpoint, SecurityAttributes};

const DEADLINE_MS: u64 = 5_000;
const MARKER: &str = "pr119-private-marker";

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
async fn cm_rejects_untrusted_permissions_before_sending() -> ResultType<()> {
    let owner = platform::current_process_user_sid_string()?;
    for valid_permissions in [true, false] {
        let attributes = if valid_permissions {
            cm::listener_security_attributes()?
        } else {
            SecurityAttributes::from_sddl(&format!("O:{owner}D:P(A;;GA;;;WD)"))?
        };
        let path = parity_tokio_ipc::dummy_endpoint();
        let mut endpoint = Endpoint::new(path.clone());
        endpoint.set_security_attributes(attributes);
        let mut incoming = endpoint.incoming()?;

        let result = hbb_common::timeout(DEADLINE_MS, send_marker(&path)).await?;
        let mut peer = hbb_common::timeout(DEADLINE_MS, incoming.next())
            .await?
            .expect("The private pipe did not accept the connection")?;
        if valid_permissions {
            let _client = result?;
            let frame = Connection::new(peer).next_timeout(DEADLINE_MS).await?;
            assert!(matches!(frame, Some(Data::ChatMessage { text }) if text == MARKER));
        } else {
            let error = result
                .err()
                .expect("Accepted untrusted test pipe permissions");
            assert_eq!(
                error.to_string(),
                "IPC server grants untrusted users more than client access",
            );
            match hbb_common::timeout(DEADLINE_MS, peer.read(&mut [0])).await? {
                Ok(bytes) => assert_eq!(bytes, 0),
                Err(error) => assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe),
            }
        }
    }
    Ok(())
}
