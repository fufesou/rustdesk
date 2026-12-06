use crate::ipc::{ConnectionTmpl, Data};
use hbb_common::{
    anyhow::ensure,
    tokio::{
        self,
        io::{AsyncRead, AsyncWrite},
        sync::watch,
    },
    ResultType,
};
use std::future::Future;

pub(crate) type UserChanges = watch::Receiver<Option<u32>>;

pub(super) struct Connection<T = parity_tokio_ipc::Connection> {
    stream: ConnectionTmpl<T>,
    changes: UserChanges,
}

impl<T: AsyncRead + AsyncWrite + Unpin> Connection<T> {
    pub(super) fn new(stream: T, changes: UserChanges) -> Self {
        Self {
            stream: ConnectionTmpl::new(stream),
            changes,
        }
    }

    pub(super) fn is_current(&self) -> bool {
        matches!(self.changes.has_changed(), Ok(false))
    }

    pub(super) fn spawn<F: Future<Output = ()> + Send + 'static>(
        self,
        serve: impl FnOnce(Self) -> F,
    ) {
        let mut changes = self.changes.clone();
        let handler = serve(self);
        tokio::spawn(async move {
            tokio::select! {
                biased;
                _ = changes.changed() => {}
                _ = handler => {}
            }
        });
    }

    pub(super) async fn next(&mut self) -> ResultType<Option<Data>> {
        let data = self.stream.next().await?;
        ensure!(self.is_current(), "Desktop user changed");
        Ok(data)
    }

    pub(super) async fn send(&mut self, data: &Data) -> ResultType<()> {
        self.stream.send(data).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hbb_common::tokio::{
        io::{duplex, DuplexStream},
        time::{timeout, Duration},
    };

    fn connect(changes: UserChanges) -> (Connection<DuplexStream>, ConnectionTmpl<DuplexStream>) {
        let (service, client) = duplex(128);
        (
            Connection::new(service, changes),
            ConnectionTmpl::new(client),
        )
    }

    #[tokio::test]
    async fn desktop_user_change_closes_idle_uinput_connection() {
        let (user, changes) = watch::channel(Some(1000));
        let (connection, mut client) = connect(changes);
        connection.spawn(|mut connection| async move {
            while let Ok(Some(data)) = connection.next().await {
                if connection.send(&data).await.is_err() {
                    break;
                }
            }
        });

        client.send(&Data::Empty).await.unwrap();
        assert!(matches!(client.next().await.unwrap(), Some(Data::Empty)));

        user.send_replace(Some(1001));
        let closed = timeout(Duration::from_secs(1), client.next())
            .await
            .expect("an idle connection must close on desktop user change");
        assert!(closed.is_err());
    }

    #[tokio::test]
    async fn returning_user_cannot_resume_queued_uinput_work() {
        let (user, changes) = watch::channel(Some(1000));
        let (mut old, mut client) = connect(changes);
        client.send(&Data::Empty).await.unwrap();
        user.send_replace(None);
        user.send_replace(Some(1000));
        assert!(
            old.next().await.is_err(),
            "queued work from the previous login must be discarded"
        );

        let (mut new, mut client) = connect(user.subscribe());
        client.send(&Data::Empty).await.unwrap();
        assert!(matches!(new.next().await.unwrap(), Some(Data::Empty)));
    }
}
