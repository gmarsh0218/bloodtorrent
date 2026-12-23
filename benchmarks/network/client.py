"""Python libtorrent download worker with discovery disabled."""

import sys
import time

import libtorrent as lt

session = lt.session({
    "enable_dht": False, "enable_lsd": False, "enable_natpmp": False,
    "enable_upnp": False, "enable_outgoing_utp": False,
    "listen_interfaces": "127.0.0.1:0",
})
params = lt.add_torrent_params()
params.ti = lt.torrent_info(sys.argv[1])
params.save_path = sys.argv[2]
params.flags &= ~(lt.torrent_flags.paused | lt.torrent_flags.auto_managed)
params.peers = [(ip, int(port)) for ip, port in (p.split(":") for p in sys.argv[3:])]
handle = session.add_torrent(params)
while not handle.status().is_seeding:
    time.sleep(0.002)
