//! A single test peer running inside the same disposable Android emulator as the APK.
use std::{
    env, io,
    net::{Ipv4Addr, UdpSocket},
    thread,
    time::{Duration, Instant},
};

const LAN_PORT: u16 = 21119;
const READY_TIMEOUT: Duration = Duration::from_secs(45);
const MID_SCAN: Duration = Duration::from_millis(1500);
const AFTER_DEADLINE: Duration = Duration::from_millis(3700);
const REENTRY_GAP: Duration = Duration::from_millis(350);
const PEER_ID: &str = "123456789";
const MAC: &str = "02:00:00:00:00:42";

// rendezvous.proto field 22. All fixture fields and message lengths fit in one byte.
const DISCOVERY: [u8; 2] = [0xb2, 0x01];
const PING: &[u8] = b"\x0a\x04ping\x1a";

fn pong(hostname: &str) -> Vec<u8> {
    let fields = ["pong", MAC, PEER_ID, "fixture", hostname, "Linux"];
    let mut packet = Vec::from(DISCOVERY);
    packet.push(0);
    for (index, field) in fields.iter().enumerate() {
        let tag = ((index + 1) << 3) | 2;
        packet.extend([tag as u8, field.len() as u8]);
        packet.extend(field.as_bytes());
    }
    packet[2] = (packet.len() - 3) as u8;
    packet
}

fn query(socket: &UdpSocket) -> io::Result<std::net::SocketAddr> {
    let mut buf = [0; 512];
    let (len, source) = socket.recv_from(&mut buf)?;
    let packet = &buf[..len];
    let id_length = 3 + PING.len();
    if len <= id_length + 1
        || !packet.starts_with(&DISCOVERY)
        || packet[2] as usize != len - 3
        || !packet[3..].starts_with(PING)
        || packet[id_length] as usize != len - id_length - 1
    {
        return Err(io::Error::other(
            "Expected a mobile discovery ping with an ID",
        ));
    }
    Ok(source)
}

fn main() -> io::Result<()> {
    let socket = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, LAN_PORT))?;
    socket.set_read_timeout(Some(READY_TIMEOUT))?;
    println!("READY");
    let source = query(&socket)?;
    let start = Instant::now();
    match env::args().nth(1).as_deref() {
        Some("deadline") => {
            socket.send_to(&pong("lan-first"), source)?;
            thread::sleep(MID_SCAN.saturating_sub(start.elapsed()));
            socket.send_to(&pong("lan-ready"), source)?;
            thread::sleep(AFTER_DEADLINE.saturating_sub(start.elapsed()));
            socket.send_to(&pong("lan-late"), source)?;
        }
        Some("reenter") => {
            socket.send_to(&pong("lan-repeat"), source)?;
            loop {
                let next = query(&socket)?;
                socket.send_to(&pong("lan-repeat"), next)?;
                if start.elapsed() >= REENTRY_GAP && next != source {
                    break;
                }
            }
        }
        _ => return Err(io::Error::other("Unknown test case")),
    }
    println!("DONE");
    Ok(())
}
