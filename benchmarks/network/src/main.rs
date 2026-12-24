//! Downloads or seeds with rqbit's library, for the drivers next to this crate.
//!
//! rqbit-download [--state DIR] [--stop] TORRENT DEST [PEER...]
//! rqbit-download [--state DIR] --seed TORRENT DEST        (until stdin closes)
//! rqbit-download --multi DEST -- TORRENT PEER... [-- TORRENT PEER...]...
//!
//! It says `complete` on stderr when the last piece is in, or `ready ADDRESS` when it seeds. `--state`
//! keeps resume data in DIR, and `--stop` shuts the session down properly so that all of it is written.

use librqbit::{
    AddTorrent, AddTorrentOptions, AddTorrentResponse, ListenerMode, ListenerOptions, Session,
    SessionOptions, SessionPersistenceConfig,
};
use std::io::Read;
use std::net::{Ipv4Addr, SocketAddr};
use std::path::PathBuf;
use std::{env, fs};

#[tokio::main]
async fn main() {
    let (mut multi, mut seed, mut stop, mut state) = (false, false, false, None);
    let mut rest = Vec::new();
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--multi" => multi = true,
            "--seed" => seed = true,
            "--stop" => stop = true,
            "--state" => state = Some(PathBuf::from(args.next().expect("--state DIR"))),
            _ => rest.push(arg),
        }
    }
    let addresses = |peers: &[String]| -> Vec<SocketAddr> { peers.iter().map(|p| p.parse().unwrap()).collect() };
    let (dest, jobs): (String, Vec<(String, Vec<SocketAddr>)>) = if multi {
        let groups = rest[1..].split(|a| a == "--").filter(|g| !g.is_empty());
        (rest[0].clone(), groups.map(|g| (g[0].clone(), addresses(&g[1..]))).collect())
    } else {
        (rest[1].clone(), vec![(rest[0].clone(), addresses(&rest[2..]))])
    };

    let session = Session::new_with_opts(
        dest.into(),
        SessionOptions {
            dht: None,
            listen: seed.then(|| ListenerOptions {
                mode: ListenerMode::TcpOnly,
                listen_addr: SocketAddr::from((Ipv4Addr::LOCALHOST, 0)),
                enable_upnp_port_forwarding: false,
                ipv4_only: true,
                ..Default::default()
            }),
            disable_trackers: true,
            disable_local_service_discovery: true,
            fastresume: state.is_some(),
            persistence: state.map(|folder| SessionPersistenceConfig::Json { folder: Some(folder) }),
            ..Default::default()
        },
    )
    .await
    .unwrap();

    let mut waiting = tokio::task::JoinSet::new();
    for (torrent, peers) in jobs {
        let options = AddTorrentOptions {
            overwrite: true,
            initial_peers: Some(peers),
            ..Default::default()
        };
        let added = session.add_torrent(AddTorrent::from_bytes(fs::read(torrent).unwrap()), Some(options)).await;
        // A session with saved state brings the torrent back by itself.
        let (AddTorrentResponse::Added(_, handle) | AddTorrentResponse::AlreadyManaged(_, handle)) = added.unwrap() else {
            panic!("torrent not added")
        };
        waiting.spawn(async move { handle.wait_until_completed().await });
    }
    while let Some(done) = waiting.join_next().await {
        done.unwrap().unwrap();
    }
    if seed {
        eprintln!("ready {}", session.listen_addr().expect("no listener"));
        let until_closed = || std::io::stdin().read_to_end(&mut Vec::new());
        tokio::task::spawn_blocking(until_closed).await.unwrap().unwrap();
    } else {
        eprintln!("complete");
    }
    if stop {
        session.stop().await;
    }
}
