// This protocol client and the portable host share a private network and IPC directory.
#[cfg(test)]
mod wayland_permissions {
    use crate::ipc::{self, Data};
    use base::{
        file_drop::{packet, Offer},
        message_proto::{
            file_drop::Union, option_message::BoolOption, permission_info::Permission, FileDrop,
            LoginRequest, Message, MouseEvent, OptionMessage,
        },
    };
    use hbb_common::{
        anyhow::{bail, ensure, Context},
        futures::StreamExt,
        protobuf::Message as _,
        tcp::FramedStream,
        tokio::{self, io::AsyncBufReadExt},
        ResultType,
    };
    use std::{env, fs, path::Path};

    const POINT: (i32, i32) = (530, 405);
    const HOVER: (i32, i32) = (600, 480);
    const TIMEOUT_MS: u64 = 15_000;

    struct Session {
        peer: FramedStream,
        cm: ipc::Connection,
        id: u64,
    }

    async fn receive(peer: &mut FramedStream) -> ResultType<Message> {
        let bytes = peer.next_timeout(TIMEOUT_MS).await.context("No reply")??;
        Ok(Message::parse_from_bytes(&bytes)?)
    }

    async fn login() -> ResultType<Session> {
        let mut listener = ipc::new_listener("_cm").await?;
        let mut peer = FramedStream::new("127.0.0.1:21118", None, TIMEOUT_MS).await?;
        ensure!(receive(&mut peer).await?.has_hash(), "Missing greeting");
        let mut request = Message::new();
        request.set_login_request(LoginRequest {
            username: "127.0.0.1".into(),
            my_id: "wayland-test".into(),
            my_platform: "Linux".into(),
            version: crate::VERSION.into(),
            option: Some(OptionMessage {
                enable_file_transfer: BoolOption::Yes.into(),
                ..Default::default()
            })
            .into(),
            ..Default::default()
        });
        peer.send(&request).await?;
        let mut cm = ipc::Connection::new(listener.next().await.context("Missing manager")??);
        let Some(Data::Login {
            authorized: false,
            file: true,
            keyboard: true,
            ..
        }) = cm.next_timeout(TIMEOUT_MS).await?
        else {
            bail!("Expected a new remote login with file and keyboard permissions");
        };
        cm.send(&Data::Authorize).await?;
        loop {
            let msg = receive(&mut peer).await?;
            if msg.has_login_response()
                && msg.login_response().error() != crate::client::LOGIN_MSG_NO_PASSWORD_ACCESS
            {
                let info = msg.login_response().peer_info();
                ensure!(
                    info.platform_additions.contains("has_file_drop"),
                    "No drop capability"
                );
                ensure!(
                    info.platform_additions.contains("is_wayland"),
                    "Expected Wayland"
                );
                return Ok(Session { peer, cm, id: 0 });
            }
        }
    }

    fn mounted() -> ResultType<bool> {
        Ok(fs::read_to_string("/proc/self/mountinfo")?.contains("rustdesk-drop-"))
    }

    impl Session {
        async fn reply(&mut self) -> ResultType<FileDrop> {
            loop {
                let mut msg = receive(&mut self.peer).await?;
                if msg.has_file_drop() {
                    ensure!(msg.file_drop().id == self.id, "Unexpected drop ID");
                    return Ok(msg.take_file_drop());
                }
            }
        }

        async fn start(&mut self, path: &Path) -> ResultType<Offer> {
            let paths = vec![path.display().to_string()];
            let (offer, start) = Offer::prepare(paths, POINT.0, POINT.1)?;
            self.id += 1;
            self.peer
                .send(&packet(self.id, Union::Start(start)))
                .await?;
            Ok(offer)
        }

        async fn permission(&mut self, permission: Permission, enabled: bool) -> ResultType<()> {
            let name = match permission {
                Permission::File => "file",
                Permission::Keyboard => "keyboard",
                _ => bail!("Unexpected permission"),
            };
            self.cm
                .send(&Data::SwitchPermission {
                    name: name.into(),
                    enabled,
                })
                .await?;
            loop {
                let msg = receive(&mut self.peer).await?;
                ensure!(
                    !msg.has_file_drop(),
                    "Drop completed before permission confirmation"
                );
                if msg.misc().has_permission_info() {
                    let info = msg.misc().permission_info();
                    assert_eq!(info.permission.enum_value(), Ok(permission));
                    assert_eq!(info.enabled, enabled);
                    return Ok(());
                }
            }
        }

        async fn revoke(&mut self, permission: Permission, path: &Path) -> ResultType<()> {
            let mut offer = self.start(path).await?;
            let first = self.reply().await?;
            ensure!(first.has_read() && mounted()?, "No read on a live mount");
            let bytes = offer.read(first.read())?;
            ensure!(!bytes.is_empty(), "Expected a nonempty first block");
            self.permission(permission, false).await?;
            assert_eq!(self.reply().await?.error(), "File drop cancelled");
            ensure!(!mounted()?, "Cancelled mount still active");
            // The sender may already have read a block when the permission change arrives.
            self.peer.send(&packet(self.id, Union::Data(bytes))).await?;
            assert_eq!(self.reply().await?.error(), "Permission denied");
            self.permission(permission, true).await?;
            eprintln!("Verified {permission:?} revocation, unmount and late block rejection");
            Ok(())
        }

        async fn copy(&mut self, path: &Path) -> ResultType<()> {
            let mut offer = self.start(path).await?;
            let mut reads = 0;
            loop {
                match self.reply().await?.union {
                    Some(Union::Read(read)) => {
                        let bytes = offer.read(&read)?;
                        self.peer.send(&packet(self.id, Union::Data(bytes))).await?;
                        reads += 1;
                    }
                    Some(Union::Done(true)) if reads > 0 => break,
                    Some(Union::Error(error)) => bail!("Restored transfer failed: {error}"),
                    _ => bail!("Unexpected transfer response"),
                }
            }
            ensure!(!mounted()?, "Completed mount still active");
            Ok(())
        }

        async fn hover(&mut self) -> ResultType<()> {
            let mut msg = Message::new();
            msg.set_mouse_event(MouseEvent {
                mask: crate::input::MOUSE_TYPE_MOVE,
                x: HOVER.0,
                y: HOVER.1,
                ..Default::default()
            });
            self.peer.send(&msg).await?;
            Ok(())
        }
    }

    #[tokio::test]
    async fn revoke_and_restore() -> ResultType<()> {
        ensure!(env::var("GITHUB_ACTIONS")? == "true");
        let home = env::var("HOME")?;
        let root = Path::new(&home);
        ensure!(root.starts_with(env::var("RUNNER_TEMP")?));
        let dest = root.join("destination");
        ensure!(dest.is_dir() && !mounted()?);
        let mut session = login().await?;
        let mut dialogs = tokio::io::BufReader::new(tokio::io::stdin()).lines();
        for permission in [Permission::File, Permission::Keyboard] {
            let rejected = format!("{permission:?}-revoked.bin");
            let restored = format!("{permission:?}-restored.bin");
            fs::write(root.join(&rejected), b"block requested before revocation")?;
            session.revoke(permission, &root.join(&rejected)).await?;
            // A failed FUSE read opens a modal error over the drop point in Nautilus.
            ensure!(
                dialogs.next_line().await?.as_deref() == Some("dismissed"),
                "Copy dialog still open"
            );
            session.hover().await?;
            ensure!(
                dialogs.next_line().await?.as_deref() == Some("ready"),
                "Nautilus did not receive the pointer"
            );
            fs::write(root.join(&restored), restored.as_bytes())?;
            session.copy(&root.join(&restored)).await?;
            assert_eq!(fs::read(dest.join(&restored))?, restored.as_bytes());
            // Nautilus may retain an empty placeholder after a failed read.
            if dest.join(&rejected).try_exists()? {
                assert_eq!(fs::metadata(dest.join(&rejected))?.len(), 0);
            }
            eprintln!("Verified {permission:?} recovery with the same authenticated peer");
        }
        Ok(())
    }
}
