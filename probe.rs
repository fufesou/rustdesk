use parity_tokio_ipc::Endpoint;
use std::{
    fs::OpenOptions,
    io::{self, Error, Write},
    os::windows::io::{AsRawHandle, FromRawHandle, IntoRawHandle, OwnedHandle},
    ptr,
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::windows::named_pipe::{ClientOptions, NamedPipeClient, NamedPipeServer},
    time::timeout,
};
use windows_sys::Win32::{
    Foundation::{ERROR_IO_PENDING, ERROR_PIPE_LISTENING, INVALID_HANDLE_VALUE},
    Storage::FileSystem::{
        ReadFile, FILE_FLAG_FIRST_PIPE_INSTANCE, FILE_FLAG_OVERLAPPED, PIPE_ACCESS_DUPLEX,
    },
    System::{
        Pipes::{CreateNamedPipeW, PIPE_REJECT_REMOTE_CLIENTS},
        Threading::INFINITE,
        IO::{CreateIoCompletionPort, GetQueuedCompletionStatus, OVERLAPPED},
    },
    UI::Shell::IsUserAnAdmin,
};

const TRIALS: usize = 600;
const INJECTED_TRIALS: usize = 10;
const PIPE_BUFFER: u32 = 65536;
const LISTENING: i32 = ERROR_PIPE_LISTENING as i32;
const REQUEST: u8 = b'Q';
const RESPONSE: u8 = b'A';
const DEADLINE: Duration = Duration::from_secs(2);

fn pipe_name(case: &str, index: usize) -> String {
    format!(r"\\.\pipe\rd-probe-{}-{case}-{index}", std::process::id())
}

fn server_handle(path: &str) -> io::Result<OwnedHandle> {
    let name: Vec<_> = path.encode_utf16().chain([0]).collect();
    let flags = PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | FILE_FLAG_OVERLAPPED;
    // The UTF-16 name is terminated and the new handle has exactly one owner.
    unsafe {
        let handle = CreateNamedPipeW(
            name.as_ptr(),
            flags,
            PIPE_REJECT_REMOTE_CLIENTS,
            1,
            PIPE_BUFFER,
            PIPE_BUFFER,
            0,
            ptr::null(),
        );
        if handle == INVALID_HANDLE_VALUE {
            return Err(Error::last_os_error());
        }
        Ok(OwnedHandle::from_raw_handle(handle as _))
    }
}

fn deferred_536(path: &str, size: usize) -> io::Result<bool> {
    let pipe = server_handle(path)?;
    let raw = pipe.as_raw_handle() as isize;
    // Keep the buffer and OVERLAPPED alive until the matching packet is dequeued.
    // The outer process timeout also covers a stuck kernel operation.
    unsafe {
        let port = CreateIoCompletionPort(raw, 0, 0, 1);
        if port == 0 {
            return Err(Error::last_os_error());
        }
        let _port = OwnedHandle::from_raw_handle(port as _);
        let mut op: OVERLAPPED = std::mem::zeroed();
        let mut buf = vec![0u8; size];
        if ReadFile(raw, buf.as_mut_ptr(), size as u32, ptr::null_mut(), &mut op) != 0 {
            return Err(Error::other("read succeeded without a client"));
        }
        let error = Error::last_os_error();
        match error.raw_os_error() {
            Some(LISTENING) => return Ok(false),
            Some(code) if code == ERROR_IO_PENDING as i32 => (),
            _ => return Err(error),
        }
        let mut client = OpenOptions::new().read(true).write(true).open(path);
        let write = client.as_mut().map(|file| file.write_all(&[REQUEST]));
        let mut completed = ptr::null_mut();
        let (mut bytes, mut key) = (0, 0);
        let ok = GetQueuedCompletionStatus(port, &mut bytes, &mut key, &mut completed, INFINITE);
        let result = Error::last_os_error();
        if !ptr::eq(completed, &op) {
            return Err(Error::other(format!("unexpected completion: {result}")));
        }
        write.map_err(|e| Error::other(e.to_string()))??;
        if ok != 0 {
            return Err(Error::other("pre-connect read delivered data"));
        }
        if result.raw_os_error() != Some(LISTENING) {
            return Err(result);
        }
        Ok(true)
    }
}

#[derive(Debug, Clone, Copy)]
enum Order {
    ClientFirst,
    AcceptFirst,
    RegisterAfterOpen,
}

type Pair = (NamedPipeServer, NamedPipeClient);

async fn pair(path: &str, order: Order) -> io::Result<Pair> {
    if matches!(order, Order::RegisterAfterOpen) {
        let pipe = server_handle(path)?;
        let client = ClientOptions::new().open(path)?;
        // Transfer sole ownership of this already connected, overlapped pipe to Tokio.
        let server = unsafe { NamedPipeServer::from_raw_handle(pipe.into_raw_handle())? };
        server.connect().await?;
        return Ok((server, client));
    }
    let mut incoming = Endpoint::new(path.to_owned()).incoming()?;
    let (server, client) = if matches!(order, Order::ClientFirst) {
        let client = Endpoint::connect(path).await?;
        (incoming.next().await, client)
    } else {
        let (server, client) = tokio::join!(incoming.next(), async {
            tokio::task::yield_now().await;
            Endpoint::connect(path).await
        });
        (server, client?)
    };
    Ok((
        server.ok_or_else(|| Error::other("listener ended"))??,
        client,
    ))
}

async fn read_failed((mut server, mut client): Pair) -> io::Result<bool> {
    client.write_u8(REQUEST).await?;
    match server.read_u8().await {
        Ok(REQUEST) => {
            server.write_u8(RESPONSE).await?;
            if client.read_u8().await? != RESPONSE {
                return Err(Error::other("incorrect response"));
            }
            Ok(false)
        }
        Ok(_) => Err(Error::other("incorrect request")),
        Err(error) if error.raw_os_error() == Some(LISTENING) => {
            drop(server);
            if client.read(&mut [0]).await? != 0 {
                return Err(Error::other("expected client EOF after 536"));
            }
            Ok(true)
        }
        Err(error) => Err(error),
    }
}

fn native_trials() -> io::Result<()> {
    for size in [1, 4096, PIPE_BUFFER as usize] {
        let mut deferred = 0;
        for i in 0..TRIALS {
            deferred += usize::from(deferred_536(&pipe_name("native", i), size)?);
        }
        println!(
            "Win32 size={size} sync536={} pending_then_536={deferred}",
            TRIALS - deferred
        );
    }
    Ok(())
}

async fn run_order(order: Order, trials: usize) -> io::Result<usize> {
    let mut count = 0;
    for i in 0..trials {
        let path = pipe_name(&format!("{order:?}"), i);
        let trial = async { read_failed(pair(&path, order).await?).await };
        count += usize::from(timeout(DEADLINE, trial).await??);
    }
    println!(
        "{order:?} roundtrip_ok={} first_read_536_client_eof={count}",
        trials - count
    );
    Ok(count)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> io::Result<()> {
    let mode = std::env::args()
        .nth(1)
        .ok_or_else(|| Error::other("missing mode"))?;
    // IsUserAnAdmin takes no parameters and checks the current effective token.
    println!(
        "admin={} arch={} mode={mode}",
        unsafe { IsUserAnAdmin() != 0 },
        std::env::consts::ARCH
    );
    let trials = if mode == "native" {
        tokio::task::spawn_blocking(native_trials).await??;
        TRIALS
    } else {
        INJECTED_TRIALS
    };
    let client_first = run_order(Order::ClientFirst, trials).await?;
    let accept_first = run_order(Order::AcceptFirst, trials).await?;
    if run_order(Order::RegisterAfterOpen, trials).await? != 0 {
        return Err(Error::other("register-after-open control failed"));
    }
    println!(
        "total_first_read_536_client_eof={}",
        client_first + accept_first
    );
    Ok(())
}
