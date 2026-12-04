use super::{
    append_owner_marker, proto, ClipboardContext, ClipboardSide, ARBOARD_MTX, CLIPBOARD_CTX,
    RUSTDESK_CLIPBOARD_OWNER_FORMAT,
};
use arboard::ClipboardData;
use base::message_proto::Clipboard;
use hbb_common::{log, ResultType};
use std::sync::{Arc, OnceLock};
use uuid::Uuid;

#[cfg(all(windows, feature = "flutter"))]
pub(crate) mod shutdown;

const WRITE_ERROR_LOG_INTERVAL: std::time::Duration = std::time::Duration::from_secs(30);

/// A controller connection round. The native marker contains no peer identifiers.
pub(crate) struct Source {
    token: Uuid,
    clear_on_close: OnceLock<bool>,
}

impl Source {
    pub(crate) fn new() -> Arc<Self> {
        Arc::new(Self {
            token: Uuid::new_v4(),
            clear_on_close: OnceLock::new(),
        })
    }

    fn marker(&self) -> Vec<u8> {
        let mut marker = ClipboardSide::Client.get_owner_data();
        marker.extend_from_slice(self.token.as_bytes());
        marker
    }

    pub(crate) fn write(self: &Arc<Self>, clipboards: Vec<Clipboard>) {
        let source = Arc::clone(self);
        std::thread::spawn(move || {
            let data = proto::from_multi_clipboards(clipboards);
            if data.is_empty() {
                return;
            }
            if let Err(error) = source.set(data) {
                hbb_common::throttled_log!(
                    WRITE_ERROR_LOG_INTERVAL,
                    warn,
                    "Failed to update controller clipboard: {error}"
                );
            }
        });
    }

    fn set(self: &Arc<Self>, data: Vec<ClipboardData>) -> ResultType<()> {
        let mut context = CLIPBOARD_CTX.lock().unwrap();
        // A queued copy may finish after disconnect. Keep it when this peer opted out.
        if self.clear_on_close.get() == Some(&true) {
            return Ok(());
        }
        let ctx = match context.as_mut() {
            Some(ctx) => ctx,
            None => context.insert(ClipboardContext::new()?),
        };
        let _lock = ARBOARD_MTX.lock().unwrap();
        let result = ctx
            .inner
            .set_owned_formats(&append_owner_marker(data, self.marker()));
        if matches!(result, Ok(()) | Err(arboard::Error::PartialWrite(_))) {
            ctx.controller_owner = Some(Arc::clone(self));
            #[cfg(windows)]
            ctx.pending_disconnect_clear.take();
        }
        Ok(result?)
    }

    pub(crate) fn finish(&self, enabled: bool) {
        self.clear_on_close.get_or_init(|| enabled);
    }
}

pub(crate) async fn clear_after_last_session() {
    if let Err(error) = hbb_common::tokio::task::spawn_blocking(clear_closed_owner).await {
        log::error!("Controller clipboard cleanup task failed: {error}");
    }
}

fn clear_closed_owner() {
    let mut context = CLIPBOARD_CTX.lock().unwrap();
    let Some(ctx) = context.as_mut() else { return };
    if let Err(error) = try_clear_closed_owner(ctx) {
        #[cfg(windows)]
        if let Some(source) = ctx.controller_owner.take() {
            let marker = source.marker();
            let retrying = matches!(error, arboard::Error::ClipboardOccupied)
                && retry_after_unlock(marker.clone());
            // Keep an uncleared copy out of initial sync even if no worker can finish it.
            ctx.pending_disconnect_clear = Some(super::DisconnectClear { marker, retrying });
            if retrying {
                return;
            }
        }
        log::warn!("Failed to clear the controller clipboard on disconnect: {error}");
    }
}

fn try_clear_closed_owner(ctx: &mut ClipboardContext) -> Result<(), arboard::Error> {
    #[cfg(feature = "flutter")]
    if crate::flutter::sessions::has_connected_sessions_running(
        hbb_common::rendezvous_proto::ConnType::DEFAULT_CONN,
    ) {
        return Ok(());
    }
    let Some(source) = ctx.controller_owner.as_ref() else {
        return Ok(());
    };
    let Some(&enabled) = source.clear_on_close.get() else {
        return Ok(());
    };
    if enabled {
        let _lock = ARBOARD_MTX.lock().unwrap();
        ctx.inner
            .clear_owned(RUSTDESK_CLIPBOARD_OWNER_FORMAT, &source.marker())?;
    }
    ctx.controller_owner = None;
    Ok(())
}

#[cfg(windows)]
fn retry_after_unlock(marker: Vec<u8>) -> bool {
    // Closing a clipboard handle does not notify listeners. Retry outside the session runtime.
    let worker = std::thread::Builder::new().spawn(move || loop {
        std::thread::sleep(std::time::Duration::from_millis(super::CLIPBOARD_INTERVAL));
        let mut context = CLIPBOARD_CTX.lock().unwrap();
        let Some(ctx) = context.as_mut() else { return };
        let Some(pending) = ctx.pending_disconnect_clear.as_mut() else { return };
        if pending.marker != marker {
            return;
        }
        let _lock = ARBOARD_MTX.lock().unwrap();
        match ctx.inner.clear_owned(RUSTDESK_CLIPBOARD_OWNER_FORMAT, &marker) {
            Err(arboard::Error::ClipboardOccupied) => continue,
            Err(error) => {
                log::warn!("Failed to retry controller clipboard cleanup: {error}");
                pending.retrying = false;
            }
            Ok(()) => ctx.pending_disconnect_clear = None,
        }
        return;
    });
    if let Err(error) = &worker {
        log::error!("Failed to start controller clipboard cleanup retry: {error}");
    }
    worker.is_ok()
}

#[cfg(windows)]
pub(super) fn pending_clear_marker() -> Option<Vec<u8>> {
    let context = CLIPBOARD_CTX.lock().unwrap();
    let pending = context.as_ref()?.pending_disconnect_clear.as_ref()?;
    Some(pending.marker.clone())
}

#[cfg(windows)]
pub(super) fn has_owner_marker(data: &[ClipboardData], marker: &[u8]) -> bool {
    data.iter().any(|item| match item {
        ClipboardData::Special((name, bytes)) if name == RUSTDESK_CLIPBOARD_OWNER_FORMAT => {
            // Windows can pad the marker's HGLOBAL allocation with zero bytes.
            bytes
                .strip_prefix(marker)
                .is_some_and(|padding| padding.iter().all(|&b| b == 0))
        }
        _ => false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::clipboard::ClipboardRead;

    #[cfg(windows)]
    #[test]
    #[ignore = "requires an isolated desktop clipboard"]
    fn pending_disconnect_clear_survives_a_reconnect() {
        use crate::clipboard::get_current_clipboard_msg;
        use std::time::{Duration, Instant};
        use winapi::um::winuser::{CloseClipboard, GetDesktopWindow, OpenClipboard};

        let source = Source::new();
        let text = "RustDesk clipboard test busy";
        source.set(vec![ClipboardData::Text(text.into())]).unwrap();
        source.finish(true);

        assert_ne!(unsafe { OpenClipboard(GetDesktopWindow()) }, 0);
        let cleanup = std::thread::spawn(clear_closed_owner).join();
        #[cfg(feature = "flutter")]
        let reconnected = {
            use crate::flutter::{sessions, FlutterSession};
            use hbb_common::rendezvous_proto::ConnType;

            let id = Uuid::new_v4();
            let session = FlutterSession::default();
            session
                .connection_round_state
                .lock()
                .unwrap()
                .set_connected();
            sessions::insert_session(id, ConnType::DEFAULT_CONN, session);
            id
        };
        assert_ne!(unsafe { CloseClipboard() }, 0);
        cleanup.unwrap();

        let snapshot = get_current_clipboard_msg("1.4.0", "Windows", ClipboardSide::Client);
        let mut board = arboard::Clipboard::new().unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        let cleared = loop {
            match board.get_text() {
                Ok(value) if value.is_empty() => break true,
                Ok(value) => assert_eq!(value, text),
                Err(arboard::Error::ClipboardOccupied) => (),
                Err(error) => panic!("Failed to read clipboard: {error}"),
            }
            if Instant::now() >= deadline {
                break false;
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        #[cfg(feature = "flutter")]
        crate::flutter::sessions::remove_session_by_session_id(&reconnected);
        assert!(
            snapshot.is_none(),
            "Initial sync included the disconnected peer's copy"
        );
        assert!(cleared, "The synced text was never cleared");
    }

    #[cfg(windows)]
    #[test]
    #[ignore = "requires an isolated desktop clipboard"]
    fn disconnect_clears_a_partially_published_copy() {
        let source = Source::new();
        let text = "RustDesk clipboard test partial";
        let mut clipboard = arboard::Clipboard::new().unwrap();
        let invalid_image = arboard::ImageData::png(Vec::new().into());
        assert!(source
            .set(vec![
                ClipboardData::Text(text.into()),
                ClipboardData::Image(invalid_image)
            ])
            .is_err());
        assert_eq!(clipboard.get_text().unwrap(), text);
        source.finish(true);
        clear_closed_owner();
        assert_eq!(clipboard.get_text().unwrap(), "");
    }

    #[test]
    #[ignore = "requires an isolated desktop clipboard"]
    fn disconnect_clears_only_the_current_peers_clipboard() {
        let copy = |text: &str| {
            let source = Source::new();
            source.set(vec![ClipboardData::Text(text.into())]).unwrap();
            source
        };
        let mut board = arboard::Clipboard::new().unwrap();
        let first = copy("RustDesk clipboard test first");
        let second = copy("RustDesk clipboard test second");
        first.finish(true);
        clear_closed_owner();
        assert_eq!(board.get_text().unwrap(), "RustDesk clipboard test second");
        second.finish(false);
        clear_closed_owner();
        assert_eq!(board.get_text().unwrap(), "RustDesk clipboard test second");
        let pending = "RustDesk clipboard test final copy";
        second
            .set(vec![ClipboardData::Text(pending.into())])
            .unwrap();
        assert_eq!(board.get_text().unwrap(), pending);

        let third = copy("RustDesk clipboard test synced");
        third.finish(true);
        clear_closed_owner();
        third
            .set(vec![ClipboardData::Text(pending.into())])
            .unwrap();
        assert_eq!(board.get_text().unwrap(), "");
        assert!(ClipboardContext::new()
            .unwrap()
            .get(ClipboardSide::Host, ClipboardRead::Changed)
            .unwrap()
            .is_empty());

        let fourth = copy("RustDesk clipboard test synced again");
        board.set_text("RustDesk clipboard test local").unwrap();
        fourth.finish(true);
        clear_closed_owner();
        assert_eq!(board.get_text().unwrap(), "RustDesk clipboard test local");
    }
}
