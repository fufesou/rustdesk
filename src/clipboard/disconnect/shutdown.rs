use super::CLIPBOARD_CTX;
use hbb_common::{bail, ResultType};
use std::{
    sync::TryLockError,
    thread,
    time::{Duration, Instant},
};

const EXIT_TIMEOUT: Duration = Duration::from_secs(2);
const POLL_INTERVAL: Duration = Duration::from_millis(50);

pub(crate) fn wait_for_cleanup() -> ResultType<()> {
    let start = Instant::now();
    loop {
        match CLIPBOARD_CTX.try_lock() {
            Ok(context) => {
                let Some(ctx) = context.as_ref() else {
                    return Ok(());
                };
                // The I/O task records the source's preference when it receives the close.
                let owner_pending = ctx
                    .controller_owner
                    .as_ref()
                    .is_some_and(|source| source.clear_on_close.get() != Some(&false));
                let retrying = ctx
                    .pending_disconnect_clear
                    .as_ref()
                    .is_some_and(|clear| clear.retrying);
                if !owner_pending && !retrying {
                    return Ok(());
                }
            }
            Err(TryLockError::WouldBlock) => (),
            Err(TryLockError::Poisoned(_)) => bail!("Controller clipboard state is poisoned"),
        }
        let remaining = EXIT_TIMEOUT.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            bail!("Clipboard cleanup did not finish within {EXIT_TIMEOUT:?}. Synced contents may remain.");
        }
        thread::sleep(POLL_INTERVAL.min(remaining));
    }
}

#[cfg(test)]
mod tests {
    use super::super::{clear_closed_owner, Source};
    use arboard::{Clipboard, ClipboardData};
    use std::{thread, time::Duration};

    #[test]
    #[ignore = "requires an isolated desktop clipboard"]
    fn final_window_waits_for_the_disconnecting_peers_clipboard() {
        let source = Source::new();
        source
            .set(vec![ClipboardData::Text(
                "RustDesk final window test".into(),
            )])
            .unwrap();
        let text_at_exit = thread::scope(|scope| {
            scope.spawn(move || {
                thread::sleep(Duration::from_millis(100));
                source.finish(true);
                clear_closed_owner();
            });
            crate::flutter_ffi::main_set_common("wait-for-clipboard-cleanup".into(), String::new());
            Clipboard::new().unwrap().get_text().unwrap()
        });
        assert_eq!(text_at_exit, "");
    }
}
