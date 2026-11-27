use super::libc;
#[cfg(feature = "flutter")]
use hbb_common::{
    anyhow::{anyhow, ensure},
    config::{unix_unlock_pin::sync_user_pin, Config},
    ResultType,
};
use std::io::ErrorKind;

pub(super) fn uses_user_pin() -> bool {
    // A stopped daemon still owns its PIN, independently of the user's LaunchAgent.
    let plist = format!(
        "/Library/LaunchDaemons/{}_service.plist",
        crate::get_full_name()
    );
    (unsafe { libc::geteuid() } != 0)
        && matches!(std::fs::symlink_metadata(plist), Err(e) if e.kind() == ErrorKind::NotFound)
}

#[cfg(feature = "flutter")]
pub(super) async fn set_user_pin(pin: String) -> ResultType<()> {
    use super::{Data, TIMEOUT_MS};
    use crate::ipc::unix_credentials::verified_main;

    ensure!(!Config::is_disable_unlock_pin(), "Unlock PIN is disabled");
    let mut server = match verified_main(TIMEOUT_MS, unsafe { libc::geteuid() }).await {
        Ok(server) => server,
        Err(err)
            if err.downcast_ref::<std::io::Error>().is_some_and(|e| {
                matches!(e.kind(), ErrorKind::NotFound | ErrorKind::ConnectionRefused)
            }) =>
        {
            return sync_user_pin(Some(&pin));
        }
        Err(err) => return Err(err),
    };
    server.send_config("unlock-pin", pin).await?;
    match server.next_timeout(TIMEOUT_MS).await? {
        Some(Data::Config((name, None))) if name == "unlock-pin" => sync_user_pin(None),
        Some(Data::SecurityConfigError(error)) => Err(anyhow!(error)),
        _ => Err(anyhow!("The user server did not confirm the PIN change")),
    }
}

#[cfg(feature = "flutter")]
pub(super) fn user_pin_request(action: &str) -> ResultType<String> {
    let pin = Config::get_unlock_pin();
    match action {
        "configured" => Ok((!pin.is_empty()).to_string()),
        "unlock-method" => Ok(if pin.is_empty() { "local-admin" } else { "pin" }.into()),
        _ => match action.split_once(':') {
            Some(("pin" | "check-pin", candidate)) => {
                Ok((!pin.is_empty() && pin == candidate).to_string())
            }
            _ => Err(anyhow!("Unknown local settings PIN request")),
        },
    }
}
