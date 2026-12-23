use librqbit::{AddTorrent, AddTorrentOptions, AddTorrentResponse, Session, SessionOptions};
use std::{env, fs};

#[tokio::main]
async fn main() {
    let mut args = env::args().skip(1);
    let torrent = fs::read(args.next().unwrap()).unwrap();
    let session = Session::new_with_opts(
        args.next().unwrap().into(),
        SessionOptions {
            dht: None,
            listen: None,
            disable_trackers: true,
            disable_local_service_discovery: true,
            ..Default::default()
        },
    ).await.unwrap();
    let options = AddTorrentOptions {
        initial_peers: Some(args.map(|p| p.parse().unwrap()).collect()),
        ..Default::default()
    };
    let result = session.add_torrent(AddTorrent::from_bytes(torrent), Some(options))
        .await.unwrap();
    let AddTorrentResponse::Added(_, handle) = result else { panic!("torrent not added") };
    handle.wait_until_completed().await.unwrap();
    // Tells large.py when the last piece is in.
    eprintln!("complete");
}
