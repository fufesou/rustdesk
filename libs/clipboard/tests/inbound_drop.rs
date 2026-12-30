#![cfg(windows)]

use base::{
    file_drop::{packet, Offer},
    message_proto::{file_drop::Union, message, FileDrop, Message},
};
use clipboard::platform::windows::file_drop::Target;
use hbb_common::{
    protobuf::Message as _,
    tcp::FramedStream,
    tokio,
    tokio::{
        net::{TcpListener, TcpStream},
        sync::mpsc,
        time::{sleep, Duration},
    },
};
use std::{fs, path::Path, process::Command, ptr::null};

const DROP_ID: u64 = 41;
const WAIT: Duration = Duration::from_millis(100);
const MB: usize = 1024 * 1024;
const NESTED: &str = "bundle/résumé 测试.txt";
const PAYLOAD: &str = "payload.bin";
const RIGHT: i32 = 525;

#[repr(C)]
#[derive(Default, Copy, Clone)]
struct Point {
    x: i32,
    y: i32,
}

#[repr(C)]
#[derive(Default)]
struct Rect {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

#[link(name = "user32")]
extern "system" {
    fn FindWindowExW(parent: isize, after: isize, class: *const u16, title: *const u16) -> isize;
    fn GetWindowTextW(window: isize, text: *mut u16, capacity: i32) -> i32;
    fn GetClassNameW(window: isize, text: *mut u16, capacity: i32) -> i32;
    fn EnumChildWindows(
        window: isize,
        callback: extern "system" fn(isize, isize) -> i32,
        data: isize,
    ) -> i32;
    fn GetWindowRect(window: isize, rect: *mut Rect) -> i32;
    fn WindowFromPoint(point: Point) -> isize;
    fn IsChild(parent: isize, child: isize) -> i32;
    fn IsWindowVisible(window: isize) -> i32;
    fn GetClipboardSequenceNumber() -> u32;
    fn GetForegroundWindow() -> isize;
    fn SetWindowPos(window: isize, after: isize, x: i32, y: i32, w: i32, h: i32, flags: u32)
        -> i32;
    fn SetProcessDPIAware() -> i32;
}

fn window_text(window: isize, class: bool) -> String {
    let mut text = [0; 512];
    let len = unsafe {
        if class {
            GetClassNameW(window, text.as_mut_ptr(), text.len() as i32)
        } else {
            GetWindowTextW(window, text.as_mut_ptr(), text.len() as i32)
        }
    };
    String::from_utf16_lossy(&text[..len as usize])
}

extern "system" fn find_view(window: isize, data: isize) -> i32 {
    if window_text(window, true) == "SHELLDLL_DefView" && unsafe { IsWindowVisible(window) } != 0 {
        unsafe { *(data as *mut isize) = window };
        return 0;
    }
    1
}

fn find_explorer(name: &str) -> Option<isize> {
    let class: Vec<_> = "CabinetWClass\0".encode_utf16().collect();
    let mut window = 0;
    loop {
        window = unsafe { FindWindowExW(0, window, class.as_ptr(), null()) };
        if window == 0 {
            return None;
        }
        if window_text(window, false).contains(name) {
            return Some(window);
        }
    }
}

async fn explorer(folder: &Path, left: i32) -> isize {
    let name = folder.file_name().unwrap().to_str().unwrap();
    fs::create_dir(folder).unwrap();
    Command::new("explorer.exe")
        .arg(format!("/n,{}", folder.display()))
        .spawn()
        .unwrap();
    for _ in 0..80 {
        sleep(WAIT).await;
        if let Some(window) = find_explorer(name) {
            assert_ne!(
                unsafe { SetWindowPos(window, 0, left, 10, 510, 550, 0x40) },
                0
            );
            return window;
        }
    }
    panic!("Explorer did not open the requested folder");
}

async fn point_in_view(window: isize) -> Point {
    for _ in 0..60 {
        sleep(WAIT).await;
        let mut view: isize = 0;
        let mut r = Rect::default();
        unsafe {
            EnumChildWindows(window, find_view, &mut view as *mut isize as isize);
            if view == 0 || GetWindowRect(view, &mut r) == 0 {
                continue;
            }
            let point = Point {
                x: (r.left + r.right) / 2,
                y: (r.top + r.bottom) / 2,
            };
            let child = WindowFromPoint(point);
            if child == view || IsChild(view, child) != 0 {
                return point;
            }
        }
    }
    panic!("No visible Explorer folder view under pointer");
}

async fn loopback() -> (FramedStream, FramedStream) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let client = TcpStream::connect(addr).await.unwrap();
    let (server, other) = listener.accept().await.unwrap();
    (
        FramedStream::from(client, addr),
        FramedStream::from(server, other),
    )
}

async fn receive(socket: &mut FramedStream) -> FileDrop {
    let bytes = socket.next_timeout(10000).await.unwrap().unwrap();
    let msg = Message::parse_from_bytes(&bytes).unwrap();
    let Some(message::Union::FileDrop(drop)) = msg.union else {
        panic!("Wrong message")
    };
    assert_eq!(drop.id, DROP_ID);
    drop
}

async fn transfer(source: &Path, point: Point) -> usize {
    let (mut client, mut server) = loopback().await;
    let paths = [PAYLOAD, "empty.txt", "bundle"]
        .iter()
        .map(|name| source.join(name).to_string_lossy().into_owned())
        .collect();
    let (mut offer, start) = Offer::prepare(paths, point.x, point.y).unwrap();
    assert_eq!(start.files.len(), 4);
    client
        .send(&packet(DROP_ID, Union::Start(start)))
        .await
        .unwrap();
    let (tx, mut rx) = mpsc::unbounded_channel();
    let mut target = Target::default();
    let mut served = 0;
    loop {
        let request = receive(&mut server).await;
        let tx = tx.clone();
        target
            .receive(
                request,
                Box::new(move |msg| {
                    tx.send(msg)?;
                    Ok(())
                }),
            )
            .unwrap();
        let reply = tokio::time::timeout(Duration::from_secs(12), rx.recv())
            .await
            .unwrap()
            .unwrap();
        server.send(&reply).await.unwrap();
        let response = receive(&mut client).await;
        match response.union.unwrap() {
            Union::Read(request) => {
                let data = offer.read(&request).unwrap();
                served += data.len();
                client
                    .send(&packet(DROP_ID, Union::Data(data)))
                    .await
                    .unwrap();
            }
            Union::Done(true) => return served,
            other => panic!("Rejected drop: {other:?}"),
        }
    }
}

#[tokio::test]
async fn explorer_uses_drop_location_without_replacing_the_clipboard() {
    assert_eq!(std::env::var("GITHUB_ACTIONS").as_deref(), Ok("true"));
    unsafe {
        SetProcessDPIAware();
    }
    let root = std::env::temp_dir().join(format!("rustdesk-drop-{}", std::process::id()));
    let source = root.join("source");
    fs::create_dir_all(source.join("bundle")).unwrap();
    let payload: Vec<u8> = (0..(2 * MB + 37)).map(|n| (n % 251) as u8).collect();
    fs::write(source.join(PAYLOAD), &payload).unwrap();
    fs::write(source.join("empty.txt"), []).unwrap();
    fs::write(source.join(NESTED), "文件内容").unwrap();
    for background in [false, true] {
        let destination = root.join(format!("rd-drop-background-{background}"));
        // Explorer can raise the first folder again after its copy completes.
        let window = explorer(&destination, if background { 0 } else { RIGHT }).await;
        if background {
            let other = explorer(&root.join("rd-other-window"), RIGHT).await;
            sleep(WAIT * 5).await;
            assert_eq!(unsafe { GetForegroundWindow() }, other);
        }
        let point = point_in_view(window).await;
        assert_eq!(unsafe { GetForegroundWindow() } != window, background);
        let before = unsafe { GetClipboardSequenceNumber() };
        let served = transfer(&source, point).await;
        for name in [PAYLOAD, "empty.txt", NESTED] {
            let actual = fs::read(destination.join(name)).unwrap();
            let expected = fs::read(source.join(name)).unwrap();
            assert!(actual == expected, "Bytes differ for {name}");
            println!(
                "background={background}, {name}, {} bytes verified",
                actual.len()
            );
        }
        assert_eq!(before, unsafe { GetClipboardSequenceNumber() });
        assert!(served >= payload.len());
        println!("Copied {served} bytes with clipboard unchanged");
    }
}
