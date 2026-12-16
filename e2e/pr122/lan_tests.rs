use super::{discovery, handle_received_peers, spawn_wait_responses, BroadcastSockets};
use hbb_common::{
    config::{DiscoveryPeer, LanPeers, APP_NAME},
    protobuf::Message as _,
    rendezvous_proto::{PeerDiscovery, RendezvousMessage},
    tokio::{
        self,
        sync::mpsc,
        time::{sleep, Instant},
    },
};
#[cfg(windows)]
use std::io;
use std::{
    collections::HashMap,
    net::{Ipv4Addr, UdpSocket},
    sync::atomic::{AtomicBool, Ordering},
    time::Duration,
};

const DEVICES: usize = 1024;
const ADDRESSES: usize = 16;
const PER_SOURCE: usize = 16;
const MAC: &str = "02:00:00:00:00:01";
const ETHERNET: &str = "02:00:00:00:00:02";
const PEER: &str = "123456";
const OTHER: &str = "654321";
const IP: &str = "192.0.2.1";
const WINDOW: Duration = Duration::from_secs(3);

// The runner serializes tests. Only the slow-enumeration case uses a synthetic interface.
static SLOW_INTERFACE: AtomicBool = AtomicBool::new(false);

pub(super) mod test_net {
    use super::{Duration, Ipv4Addr, Ordering, MAC, SLOW_INTERFACE, WINDOW};
    use ::default_net::{ip::Ipv4Net, mac::MacAddr, Interface};

    pub fn get_interfaces() -> Vec<Interface> {
        if !SLOW_INTERFACE.load(Ordering::Relaxed) {
            return ::default_net::get_interfaces();
        }
        const LOOPBACK_PREFIX: u8 = 8;
        std::thread::sleep(WINDOW + Duration::from_millis(400));
        let mut interface = Interface::dummy();
        interface
            .ipv4
            .push(Ipv4Net::new(Ipv4Addr::LOCALHOST, LOOPBACK_PREFIX));
        interface.mac_addr = Some(MacAddr::from_hex_format(MAC));
        vec![interface]
    }
}

// The pinned baseline compiles against the same hbb_common revision as the PR.
mod baseline {
    include!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../baseline/src/lan.rs"
    ));

    pub(super) async fn receive(socket: UdpSocket) {
        let rx = spawn_wait_responses(vec![socket]);
        handle_received_peers(rx).await.unwrap();
    }
}

fn isolate_cache(case: &str) {
    let name = format!("RustDeskLanTest{}{}", std::process::id(), case);
    *APP_NAME.write().unwrap() = name;
    assert!(LanPeers::modify_time().is_err());
}

fn peer(id: &str, ip: &str, mac: &str) -> DiscoveryPeer {
    DiscoveryPeer {
        id: id.into(),
        username: "测试".into(),
        hostname: "desktop".into(),
        platform: "Linux".into(),
        online: true,
        ip_mac: HashMap::from([(ip.into(), mac.into())]),
    }
}

fn loopback(id: &str, name: &str, macs: &[&str]) -> UdpSocket {
    let receiver = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    queue_replies(&receiver, (id, name), macs);
    receiver
}

fn queue_replies(receiver: &UdpSocket, (id, name): (&str, &str), macs: &[&str]) {
    let sender = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let target = (Ipv4Addr::LOCALHOST, receiver.local_addr().unwrap().port());
    for &mac in macs {
        let mut msg = RendezvousMessage::new();
        msg.set_peer_discovery(PeerDiscovery {
            cmd: "pong".into(),
            id: id.into(),
            username: name.into(),
            hostname: "desktop".into(),
            platform: "Linux".into(),
            mac: mac.into(),
            ..Default::default()
        });
        let bytes = msg.write_to_bytes().unwrap();
        assert_eq!(sender.send_to(&bytes, target).unwrap(), bytes.len());
    }
}

#[tokio::test]
async fn slow_interface_enumeration_keeps_immediate_replies() {
    const LOCAL_ID: &str = "987654";
    isolate_cache("SlowEnumeration");
    SLOW_INTERFACE.store(true, Ordering::Relaxed);
    let broadcast = tokio::task::spawn_blocking(super::create_broadcast_sockets)
        .await
        .unwrap();
    assert_eq!(broadcast.sockets.len(), 2);
    for socket in &broadcast.sockets {
        let wildcard = socket.local_addr().unwrap().ip().is_unspecified();
        let id = if wildcard { OTHER } else { PEER };
        queue_replies(socket, (id, "remote"), &[ETHERNET]);
        queue_replies(socket, (LOCAL_ID, "local"), &[MAC]);
    }
    let deadline = Instant::now() + WINDOW;
    let rx = spawn_wait_responses(broadcast, deadline);
    handle_received_peers(rx, deadline, Vec::new())
        .await
        .unwrap();
    SLOW_INTERFACE.store(false, Ordering::Relaxed);
    let saved = LanPeers::load().peers;
    assert_eq!(saved.len(), 2);
    for id in [PEER, OTHER] {
        assert!(saved.iter().any(|p| p.id == id && p.online));
    }
}

#[tokio::test]
async fn legacy_and_pr_share_loopback_replies_and_saved_peers() {
    isolate_cache("Compat");
    baseline::receive(loopback(PEER, "Müller", &[MAC])).await;
    let cached = LanPeers::load().peers;
    assert_eq!(cached.len(), 1);
    assert_eq!(cached[0].username, "Müller");

    let replies = BroadcastSockets {
        sockets: vec![loopback(PEER, "测试", &[ETHERNET, ""])],
        ..Default::default()
    };
    let deadline = Instant::now() + discovery::SCAN_DURATION;
    let rx = spawn_wait_responses(replies, deadline);
    handle_received_peers(rx, deadline, cached).await.unwrap();
    let saved = LanPeers::load().peers;
    assert_eq!(saved.len(), 1);
    assert!(saved[0].online);
    assert_eq!(saved[0].ip_mac["127.0.0.1"], ETHERNET);
    assert!(saved[0].ip_mac["127.0.0.1"].parse::<wol::MacAddr>().is_ok());
    assert_eq!(crate::ui_interface::get_lan_peers()[0]["username"], "测试");

    baseline::receive(loopback(OTHER, "guest", &[MAC])).await;
    let restored = LanPeers::load().peers;
    assert_eq!(restored.len(), 2);
    let previous = restored.iter().find(|p| p.id == PEER).unwrap();
    assert!(!previous.online && previous.username == "测试");
    assert_eq!(previous.ip_mac, saved[0].ip_mac);
    crate::ui_interface::remove_discovered(OTHER.into());
    let remaining = crate::ui_interface::get_lan_peers();
    assert_eq!(remaining.len(), 1);
    assert_eq!(remaining[0]["id"], PEER);
}

#[tokio::test(start_paused = true)]
async fn exact_username_wins_when_legacy_ids_repeat() {
    isolate_cache("Users");
    let mut first = peer(PEER, IP, MAC);
    first.username = "Bob".into();
    let mut reply = peer(PEER, "192.0.2.2", ETHERNET);
    reply.username = "Alice".into();
    let cached = vec![first, reply.clone()];
    let (tx, rx) = mpsc::channel(1);
    tx.try_send(reply).unwrap();
    drop(tx);
    handle_received_peers(rx, Instant::now() + WINDOW, cached)
        .await
        .unwrap();
    let saved = LanPeers::load().peers;
    assert_eq!(saved.len(), 2);
    assert!(saved[0].online && saved[0].username == "Alice");
    assert_eq!(saved[0].ip_mac["192.0.2.2"], ETHERNET);
    assert!(!saved[1].online && saved[1].username == "Bob");
    assert_eq!(saved[1].ip_mac[IP], MAC);
}

#[tokio::test(start_paused = true)]
async fn incremental_updates_and_final_save_reach_disk() {
    isolate_cache("Save");
    let (tx, rx) = mpsc::channel(2);
    let deadline = Instant::now() + WINDOW;
    let collect = handle_received_peers(rx, deadline, Vec::new());
    let check = async move {
        tx.try_send(peer(PEER, IP, MAC)).unwrap();
        sleep(Duration::from_millis(50)).await;
        assert_eq!(LanPeers::load().peers.len(), 1);
        tx.try_send(peer(OTHER, IP, MAC)).unwrap();
        sleep(Duration::from_millis(350)).await;
        assert_eq!(LanPeers::load().peers.len(), 1);
        tx.try_send(peer(PEER, "192.0.2.2", ETHERNET)).unwrap();
        sleep(Duration::from_millis(50)).await;
        let saved = LanPeers::load().peers;
        assert_eq!(saved.len(), 2);
        assert_eq!(saved[0].ip_mac.len(), 2);
        tx.try_send(peer(OTHER, "192.0.2.3", ETHERNET)).unwrap();
    };
    let (result, ()) = tokio::join!(collect, check);
    result.unwrap();
    assert_eq!(LanPeers::load().peers[0].ip_mac["192.0.2.3"], ETHERNET);
}

#[tokio::test(start_paused = true)]
async fn receiving_a_peer_does_not_extend_the_scan() {
    isolate_cache("Deadline");
    let (tx, rx) = mpsc::channel(1);
    let deadline = Instant::now() + WINDOW;
    tokio::time::advance(WINDOW / 2).await;
    tx.try_send(peer(PEER, IP, MAC)).unwrap();
    let collect = handle_received_peers(rx, deadline, Vec::new());
    tokio::time::timeout_at(deadline + Duration::from_millis(10), collect)
        .await
        .unwrap()
        .unwrap();
    assert!(Instant::now() >= deadline);
    assert_eq!(LanPeers::load().peers[0].id, PEER);
}

#[test]
fn changing_ips_leave_room_for_a_second_wake_on_lan_mac() {
    let saved = peer(PEER, IP, MAC);
    let wifi = peer(PEER, "192.0.2.2", MAC);
    let ethernet = peer(PEER, IP, ETHERNET);
    for (first, second) in [(wifi.clone(), ethernet.clone()), (ethernet, wifi)] {
        let updated = discovery::merge(first, Some(saved.clone()), 1).unwrap();
        assert_eq!(updated.ip_mac.len(), 1);
        let saved = discovery::merge(second, Some(updated), 1).unwrap();
        assert_eq!(saved.ip_mac[IP], ETHERNET);
        assert_eq!(saved.ip_mac["192.0.2.2"], MAC);
    }
}

async fn scan(replies: Vec<DiscoveryPeer>) -> Vec<DiscoveryPeer> {
    let cached = LanPeers::load().peers;
    let (tx, rx) = mpsc::channel(replies.len().max(1));
    for reply in replies {
        tx.try_send(reply).unwrap();
    }
    drop(tx);
    handle_received_peers(rx, Instant::now() + WINDOW, cached)
        .await
        .unwrap();
    LanPeers::load().peers
}

#[tokio::test(start_paused = true)]
async fn existing_cache_is_retained_at_and_above_capacity() {
    const LEGACY: &str = "456789";
    isolate_cache("Capacity");
    let initial: Vec<_> = (1..DEVICES)
        .map(|i| peer(&i.to_string(), IP, MAC))
        .collect();
    LanPeers::store(&initial);
    let full = scan(vec![peer(PEER, IP, MAC), peer(OTHER, IP, MAC)]).await;
    assert_eq!(full.len(), DEVICES);
    assert!(full.iter().any(|p| p.id == PEER && p.online));
    assert!(full.iter().all(|p| p.id != OTHER));

    crate::ui_interface::remove_discovered(PEER.into());
    assert_eq!(LanPeers::load().peers.len(), DEVICES - 1);
    let mut cached = scan(vec![peer(OTHER, IP, MAC)]).await;
    assert_eq!(cached.len(), DEVICES);
    assert!(cached.iter().any(|p| p.id == OTHER && p.online));
    assert!(cached.iter().all(|p| p.id != PEER));

    for (size, offline, known) in [(DEVICES, OTHER, "1"), (DEVICES + 1, LEGACY, "2")] {
        if size > DEVICES {
            cached.push(peer(offline, IP, MAC));
            LanPeers::store(&cached);
        }
        cached = scan(vec![
            peer(PEER, IP, MAC),
            peer(known, "192.0.2.2", ETHERNET),
        ])
        .await;
        assert_eq!(cached.len(), size);
        assert!(cached.iter().all(|p| p.id != PEER));
        assert!(cached
            .iter()
            .any(|p| p.id == offline && !p.online && p.ip_mac[IP] == MAC));
        let refreshed = cached.iter().find(|p| p.id == known).unwrap();
        assert!(refreshed.online);
        assert_eq!(refreshed.ip_mac.len(), 1);
        assert_eq!(refreshed.ip_mac["192.0.2.2"], ETHERNET);
    }
}

#[tokio::test(start_paused = true)]
async fn rediscovery_replaces_interfaces_but_offline_scans_keep_wake_targets() {
    isolate_cache("Interfaces");
    let wifi = peer(PEER, IP, MAC);
    let ethernet = peer(PEER, "192.0.2.2", ETHERNET);
    let mut both = wifi.ip_mac.clone();
    both.extend(ethernet.ip_mac.clone());
    for (replies, expected) in [
        (vec![wifi.clone(), ethernet.clone()], &both),
        (vec![wifi.clone()], &wifi.ip_mac),
        (vec![], &wifi.ip_mac),
        (vec![ethernet.clone()], &ethernet.ip_mac),
    ] {
        let online = !replies.is_empty();
        let saved = scan(replies).await;
        assert_eq!(saved.len(), 1);
        assert_eq!(saved[0].id, PEER);
        assert_eq!(saved[0].online, online);
        assert_eq!(&saved[0].ip_mac, expected);
    }
}

#[test]
fn interface_limit_and_usable_macs_survive_refresh() {
    let mut saved = peer(PEER, IP, MAC);
    saved.username.clear();
    for index in 2..=ADDRESSES + 1 {
        let mac = format!("02:00:00:00:00:{index:02x}");
        let new = peer(PEER, &format!("192.0.2.{index}"), &mac);
        saved = discovery::merge(new, Some(saved), DEVICES).unwrap();
    }
    assert_eq!(saved.username, "测试");
    assert_eq!(saved.ip_mac.len(), ADDRESSES);
    assert!(!saved.ip_mac.contains_key("192.0.2.17"));
    for mac in ["", "invalid"] {
        saved = discovery::merge(peer(PEER, IP, mac), Some(saved), DEVICES).unwrap();
        assert_eq!(saved.ip_mac[IP], MAC);
    }
    saved.ip_mac.insert("192.0.2.17".into(), MAC.into());
    saved.online = false;
    assert!(!discovery::incremental_saves(&[saved.clone()]));
    let updated = discovery::merge(peer(PEER, IP, ""), Some(saved), DEVICES).unwrap();
    assert!(updated.online && updated.ip_mac.is_empty());
}

#[test]
fn field_limits_are_in_bytes() {
    let valid = PeerDiscovery {
        id: PEER.into(),
        cmd: "pong".into(),
        username: "é".repeat(256),
        hostname: "h".repeat(512),
        platform: "p".repeat(64),
        mac: "m".repeat(32),
        ..Default::default()
    };
    assert!(discovery::valid_peer(&valid));
    for field in ["username", "hostname", "platform", "mac", "id"] {
        let mut invalid = valid.clone();
        match field {
            "username" => invalid.username.push('x'),
            "hostname" => invalid.hostname.push('x'),
            "platform" => invalid.platform.push('x'),
            "mac" => invalid.mac.push('x'),
            _ => invalid.id.clear(),
        }
        assert!(!discovery::valid_peer(&invalid));
    }
}

#[tokio::test]
async fn shared_receive_budget_and_queue_are_finite() {
    const PER_SOCKET: usize = PER_SOURCE / 2 + 1;
    const EXIT_GRACE: Duration = Duration::from_secs(1);
    assert_eq!(discovery::SCAN_DURATION, WINDOW);
    let sockets = BroadcastSockets {
        sockets: vec![
            loopback(PEER, "first", &[MAC; PER_SOCKET]),
            loopback(OTHER, "second", &[ETHERNET; PER_SOCKET]),
        ],
        ..Default::default()
    };
    let deadline = Instant::now() + WINDOW;
    let mut replies = spawn_wait_responses(sockets, deadline);
    assert_eq!(replies.max_capacity(), DEVICES);
    let mut ids = Vec::new();
    let exit_by = deadline + EXIT_GRACE;
    while let Some(reply) = tokio::time::timeout_at(exit_by, replies.recv())
        .await
        .unwrap()
    {
        ids.push(reply.id);
    }
    assert!(Instant::now() >= deadline);
    assert_eq!(ids.len(), PER_SOURCE);
    assert!(ids.iter().any(|id| id == PEER));
    assert!(ids.iter().any(|id| id == OTHER));

    let (tx, mut rx) = mpsc::channel(1);
    let scan = discovery::Scan::new(Instant::now() + WINDOW, tx, HashMap::new());
    let first = "192.0.2.1:10001".parse().unwrap();
    let second = "192.0.2.2:10001".parse().unwrap();
    for _ in 0..PER_SOURCE {
        assert!(scan.accept(Ok((1, first))).unwrap().is_some());
    }
    assert!(scan.accept(Ok((1, first))).unwrap().is_none());
    assert!(scan.accept(Ok((1, second))).unwrap().is_some());
    for _ in PER_SOURCE + 2..DEVICES * ADDRESSES {
        scan.accept(Ok((1, first))).unwrap();
    }
    assert!(scan.accept(Ok((1, second))).is_err());
    scan.submit(peer(PEER, IP, MAC));
    scan.submit(peer(OTHER, IP, MAC));
    assert_eq!(rx.try_recv().unwrap().id, PEER);
    assert!(rx.try_recv().is_err());
    drop(rx);
    assert!(!scan.is_open());
}

#[cfg(windows)]
#[test]
fn windows_datagram_error_allows_the_next_reply() {
    const WSAEMSGSIZE: i32 = 10040;
    let (tx, _rx) = mpsc::channel(1);
    let scan = discovery::Scan::new(Instant::now() + WINDOW, tx, HashMap::new());
    let error = io::Error::from_raw_os_error(WSAEMSGSIZE);
    assert!(scan.accept(Err(error)).unwrap().is_none());
    let packet = (1, "192.0.2.1:10001".parse().unwrap());
    assert_eq!(scan.accept(Ok(packet)).unwrap(), Some(packet));
    assert!(scan
        .accept(Err(io::ErrorKind::PermissionDenied.into()))
        .is_err());
}
