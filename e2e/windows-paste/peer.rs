// A one-way file clipboard and drop controller for the disposable Windows desktop.
#[path = "../../../src/clipboard_file.rs"]
mod wire;

use base::{
    file_drop::{packet, Offer},
    message_proto::{
        file_drop::Union, option_message::BoolOption, LoginRequest, Message, OptionMessage,
    },
};
use clipboard::{get_rx_cliprdr_client, platform::create_cliprdr_context, ClipboardFile};
use hbb_common::{
    anyhow::{bail, ensure, Context},
    protobuf::Message as _,
    sha2::{Digest, Sha256},
    tcp::FramedStream,
    tokio::{self, io::AsyncBufReadExt},
    ResultType,
};
use std::{env, fs, path::Path, ptr};

const TIMEOUT_MS: u64 = 30_000;
const DROP_ID: u64 = 11;
const GENERIC_ALL: u32 = 0x10000000;
const CF_HDROP: u32 = 15;
const GMEM_MOVEABLE: u32 = 2;

#[link(name = "user32")]
extern "system" {
    fn CreateWindowStationW(name: *const u16, flags: u32, access: u32, sa: usize) -> usize;
    fn SetProcessWindowStation(station: usize) -> i32;
    fn CreateDesktopW(
        name: *const u16,
        device: usize,
        mode: usize,
        flags: u32,
        access: u32,
        sa: usize,
    ) -> usize;
    fn SetThreadDesktop(desktop: usize) -> i32;
    fn CreateWindowExW(
        ex: u32,
        class: *const u16,
        title: *const u16,
        style: u32,
        x: i32,
        y: i32,
        w: i32,
        h: i32,
        parent: isize,
        menu: usize,
        instance: usize,
        arg: usize,
    ) -> usize;
    fn GetOpenClipboardWindow() -> usize;
    fn IsClipboardFormatAvailable(format: u32) -> i32;
    fn OpenClipboard(owner: usize) -> i32;
    fn EmptyClipboard() -> i32;
    fn SetClipboardData(format: u32, data: usize) -> usize;
    fn CloseClipboard() -> i32;
}

#[link(name = "kernel32")]
extern "system" {
    fn GlobalAlloc(flags: u32, size: usize) -> usize;
    fn GlobalLock(memory: usize) -> *mut u8;
    fn GlobalUnlock(memory: usize) -> i32;
}

fn private_clipboard() -> ResultType<usize> {
    const HWND_MESSAGE: isize = -3;
    // A second desktop on WinSta0 would still share the receiver's clipboard.
    let name: Vec<_> = format!("DropTest{}\0", std::process::id())
        .encode_utf16()
        .collect();
    let desktop: Vec<_> = "Default\0".encode_utf16().collect();
    unsafe {
        let station = CreateWindowStationW(name.as_ptr(), 0, GENERIC_ALL, 0);
        ensure!(
            station != 0,
            "CreateWindowStation {:?}",
            std::io::Error::last_os_error()
        );
        ensure!(
            SetProcessWindowStation(station) != 0,
            "SetProcessWindowStation"
        );
        let desk = CreateDesktopW(desktop.as_ptr(), 0, 0, 0, GENERIC_ALL, 0);
        ensure!(desk != 0 && SetThreadDesktop(desk) != 0, "SetThreadDesktop");
        let class: Vec<_> = "STATIC\0".encode_utf16().collect();
        let owner = CreateWindowExW(
            0,
            class.as_ptr(),
            ptr::null(),
            0,
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            0,
            0,
            0,
        );
        ensure!(
            owner != 0,
            "Clipboard owner: {}",
            std::io::Error::last_os_error()
        );
        Ok(owner)
    }
}

// Only Explorer's file selection crosses into the private clipboard. RustDesk
// opens the files itself when the receiving Explorer asks for the contents.
fn select_files(root: &Path, owner: usize) -> ResultType<()> {
    let list = fs::read(root.join("selection.bin"))?;
    ensure!(
        (20..4096).contains(&list.len()),
        "Invalid Explorer selection"
    );
    unsafe {
        let memory = GlobalAlloc(GMEM_MOVEABLE, list.len());
        let out = GlobalLock(memory);
        ensure!(!out.is_null(), "GlobalLock");
        ptr::copy_nonoverlapping(list.as_ptr(), out, list.len());
        GlobalUnlock(memory);
        if OpenClipboard(owner) == 0 {
            let error = std::io::Error::last_os_error();
            bail!(
                "OpenClipboard: {error}, busy={}",
                GetOpenClipboardWindow() != 0
            );
        }
        ensure!(
            EmptyClipboard() != 0,
            "EmptyClipboard: {}",
            std::io::Error::last_os_error()
        );
        let copied = SetClipboardData(CF_HDROP, memory);
        ensure!(CloseClipboard() != 0 && copied != 0, "SetClipboardData");
        ensure!(
            IsClipboardFormatAvailable(CF_HDROP) != 0,
            "Private selection missing"
        );
        println!(
            "Private clipboard received Explorer selection ({} descriptor bytes)",
            list.len()
        );
    }
    Ok(())
}

async fn receive(peer: &mut FramedStream) -> ResultType<Message> {
    let data = peer
        .next_timeout(TIMEOUT_MS)
        .await
        .context("No host reply")??;
    Ok(Message::parse_from_bytes(&data)?)
}

async fn login() -> ResultType<FramedStream> {
    let mut peer = FramedStream::new("127.0.0.1:21118", None, TIMEOUT_MS).await?;
    let greeting = receive(&mut peer).await?;
    ensure!(greeting.has_hash(), "Missing greeting");
    let salt = greeting.hash();
    let first = Sha256::new()
        .chain_update(env::var("DROP_PASSWORD")?)
        .chain_update(&salt.salt)
        .finalize();
    let password = Sha256::new()
        .chain_update(first)
        .chain_update(&salt.challenge)
        .finalize();
    let mut request = Message::new();
    request.set_login_request(LoginRequest {
        username: "127.0.0.1".into(),
        my_id: "clipboard-test".into(),
        my_platform: "Windows".into(),
        version: env::var("DROP_VERSION")?,
        password: password.to_vec().into(),
        option: Some(OptionMessage {
            enable_file_transfer: BoolOption::Yes.into(),
            disable_audio: BoolOption::Yes.into(),
            ..Default::default()
        })
        .into(),
        ..Default::default()
    });
    peer.send(&request).await?;
    loop {
        let msg = receive(&mut peer).await?;
        if msg.has_login_response() {
            let response = msg.login_response();
            ensure!(response.has_peer_info(), "Host rejected test login");
            let features = &response.peer_info().platform_additions;
            ensure!(features.contains("has_file_drop") && features.contains("has_file_clipboard"));
            return Ok(peer);
        }
    }
}

async fn drop_file(peer: &mut FramedStream, root: &Path) -> ResultType<()> {
    let path = root.join("drag.bin");
    let (mut offer, start) = Offer::prepare(
        vec![path.display().to_string()],
        env::var("DROP_X")?.parse()?,
        env::var("DROP_Y")?.parse()?,
    )?;
    peer.send(&packet(DROP_ID, Union::Start(start))).await?;
    let mut served = 0;
    loop {
        let mut msg = receive(peer).await?;
        if !msg.has_file_drop() {
            ensure!(
                !msg.has_cliprdr(),
                "Unexpected clipboard traffic during drop"
            );
            continue;
        }
        let drop = msg.take_file_drop();
        ensure!(drop.id == DROP_ID);
        match drop.union {
            Some(Union::Read(range)) => {
                let data = offer.read(&range)?;
                served += data.len();
                peer.send(&packet(DROP_ID, Union::Data(data))).await?;
            }
            Some(Union::Done(true)) => {
                ensure!(served >= path.metadata()?.len() as usize);
                println!("RustDesk drop served {served} bytes and received Done");
                fs::write(root.join("done"), b"ok")?;
                return Ok(());
            }
            _ => bail!("Unexpected drop result {:?}", drop.error()),
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ResultType<()> {
    ensure!(env::var("GITHUB_ACTIONS")? == "true");
    let owner = private_clipboard()?;
    let root = Path::new(&env::var("RUNNER_TEMP")?).join("rd-drop-fixture");
    let (id, rx) = get_rx_cliprdr_client("clipboard-test");
    let mut rx = rx.lock().await;
    let mut context = create_cliprdr_context(true, false, 30)?;
    let mut peer = login().await?;
    let mut input = tokio::io::BufReader::new(tokio::io::stdin()).lines();
    println!("Authenticated Windows protocol controller with a private clipboard");
    fs::write(root.join("ready"), b"ok")?;
    let mut sent = 0;
    loop {
        tokio::select! {
            command = input.next_line() => match command?.as_deref() {
                Some("copy") => select_files(&root, owner)?,
                Some("drop") => drop_file(&mut peer, &root).await?,
                Some("end") => break,
                _ => bail!("Missing command"),
            },
            reply = rx.recv() => {
                let clip = reply.context("Clipboard channel closed")?;
                if matches!(clip, ClipboardFile::FormatList { .. }) {
                    println!("Sending private clipboard offer");
                }
                if let ClipboardFile::FileContentsResponse { requested_data, .. } = &clip {
                    sent += requested_data.len();
                }
                if !matches!(clip, ClipboardFile::Files { .. }) {
                    peer.send(&wire::clip_2_msg(clip)).await?;
                }
            },
            msg = receive(&mut peer) => {
                let mut msg = msg?;
                if msg.has_cliprdr() {
                    if msg.cliprdr().has_format_data_request() {
                        println!("Host requested file descriptors");
                    }
                    let clip = wire::msg_2_clip(msg.take_cliprdr()).context("Unknown clipboard request")?;
                    // Explorer Ctrl+C also advertises its local selection in the reverse direction.
                    if !matches!(clip, ClipboardFile::FormatList { .. } | ClipboardFile::TryEmpty) {
                        context.server_clip_file(id, clip)?;
                    }
                }
            }
        }
    }
    println!("RustDesk clipboard served {sent} bytes");
    ensure!(
        sent >= env::var("MIN_PASTE_BYTES")?.parse::<usize>()?,
        "Missing clipboard data"
    );
    Ok(())
}
