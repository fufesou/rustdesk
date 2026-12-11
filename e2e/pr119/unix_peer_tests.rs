use super::{verify_main_peer, verify_scoped_server_uid, Connection, ResultType};
use hbb_common::tokio::{self, io::AsyncReadExt, net::UnixStream};

const DEADLINE_MS: u64 = 5_000;

async fn private_connection() -> ResultType<(Connection, UnixStream)> {
    let path = parity_tokio_ipc::dummy_endpoint();
    let mut incoming = parity_tokio_ipc::Endpoint::new(path.clone()).incoming()?;
    let peer = UnixStream::connect(&path).await;
    std::fs::remove_file(path)?;
    let stream = hbb_common::timeout(DEADLINE_MS, incoming.next())
        .await?
        .expect("The private endpoint closed before accepting the test connection")?;
    Ok((Connection::new(stream), peer?))
}

#[tokio::test]
async fn main_checks_kernel_uid_on_private_connection() -> ResultType<()> {
    let (connection, mut peer) = private_connection().await?;
    let own_uid = unsafe { hbb_common::libc::geteuid() };
    verify_main_peer(&connection, own_uid)?;

    let mismatched_uid = if own_uid == 0 { 1 } else { 0 };
    let error = verify_main_peer(&connection, mismatched_uid).expect_err("Accepted the wrong UID");
    assert_eq!(error.to_string(), "Unexpected main IPC server UID");
    drop(connection);
    assert_eq!(
        hbb_common::timeout(DEADLINE_MS, peer.read(&mut [0])).await??,
        0
    );
    Ok(())
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn uinput_checks_kernel_uid_on_private_connection() -> ResultType<()> {
    let (connection, mut peer) = private_connection().await?;
    let own_uid = unsafe { hbb_common::libc::geteuid() };
    assert_ne!(own_uid, 0, "This test requires an unprivileged runner");
    assert_eq!(connection.peer_uid(), Some(own_uid));
    for channel in ["_uinput_keyboard", "_uinput_mouse", "_uinput_control"] {
        assert!(verify_scoped_server_uid(|| connection.peer_uid(), channel, own_uid).is_err());
    }
    drop(connection);
    assert_eq!(
        hbb_common::timeout(DEADLINE_MS, peer.read(&mut [0])).await??,
        0
    );
    Ok(())
}
