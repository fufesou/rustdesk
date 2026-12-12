use hbb_common::{
    config::{Config, APP_NAME},
    tokio::{self, process::Command, time::timeout},
};
use std::{env, path::PathBuf, time::Duration};

const TEST_APP: &str = "RUSTDESK_TEST_CM_LISTENER_APP";
const PEER_REJECTED: i32 = 42;

#[tokio::test]
async fn windows_cm_rejects_a_different_client_executable() {
    let Ok(app_name) = env::var(TEST_APP) else {
        // APP_NAME also selects the main pipe used to verify a SYSTEM host.
        // Isolate both pipe names from parallel tests and any installed RustDesk.
        let thread = std::thread::current();
        let child = Command::new(env::current_exe().unwrap())
            .args(["--exact", thread.name().unwrap(), "--nocapture"])
            .env(TEST_APP, format!("rd-cm-{}", uuid::Uuid::new_v4()))
            .kill_on_drop(true)
            .output();
        let output = timeout(Duration::from_secs(30), child)
            .await
            .expect("isolated CM test timed out")
            .unwrap();
        assert_eq!(
            output.status.code(),
            Some(PEER_REJECTED),
            "{}{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        return;
    };

    *APP_NAME.write().unwrap() = app_name;
    #[cfg(feature = "flutter")]
    super::connection_manager::cm_init();
    #[cfg(not(feature = "flutter"))]
    let _cm = super::cm::SciterConnectionManager::new();

    assert_client_receives_eof().await;
    std::process::exit(PEER_REJECTED);
}

async fn assert_client_receives_eof() {
    // PowerShell inherits our account and session. It only connects and waits for EOF.
    let script = r#"$ErrorActionPreference = 'Stop'
$pipe = [IO.Pipes.NamedPipeClientStream]::new('.', $env:RUSTDESK_TEST_CM_PIPE, [IO.Pipes.PipeDirection]::In)
$pipe.Connect(5000)
if ($pipe.ReadByte() -ne -1) { throw 'CM sent data to an unverified client' }"#;
    let path = Config::ipc_path("_cm");
    let powershell = PathBuf::from(env::var_os("SystemRoot").unwrap())
        .join(r"System32\WindowsPowerShell\v1.0\powershell.exe");
    let client = Command::new(powershell)
        .args(["-NoProfile", "-NonInteractive", "-Command", script])
        .env(
            "RUSTDESK_TEST_CM_PIPE",
            path.strip_prefix(r"\\.\pipe\").unwrap(),
        )
        .kill_on_drop(true)
        .output();
    let output = timeout(Duration::from_secs(15), client)
        .await
        .expect("CM kept the unverified client connected")
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}
