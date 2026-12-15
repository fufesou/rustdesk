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
