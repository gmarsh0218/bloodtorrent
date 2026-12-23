#include <libtorrent/session.hpp>
#include <libtorrent/torrent_info.hpp>
#include <libtorrent/torrent_status.hpp>
#include <chrono>
#include <thread>

namespace lt = libtorrent;

int main(int argc, char** argv) {
    lt::settings_pack settings;
    for (auto key : {lt::settings_pack::enable_dht, lt::settings_pack::enable_lsd,
                     lt::settings_pack::enable_natpmp, lt::settings_pack::enable_upnp,
                     lt::settings_pack::enable_outgoing_utp})
        settings.set_bool(key, false);
    settings.set_str(lt::settings_pack::listen_interfaces, "127.0.0.1:0");
    lt::session session(settings);
    lt::add_torrent_params params;
    params.ti = std::make_shared<lt::torrent_info>(argv[1]);
    params.save_path = argv[2];
    params.flags &= ~(lt::torrent_flags::paused | lt::torrent_flags::auto_managed);
    for (int i = 3; i < argc; ++i) {
        std::string peer(argv[i]);
        auto split = peer.find(':');
        params.peers.emplace_back(lt::make_address(peer.substr(0, split)),
                                  std::stoi(peer.substr(split + 1)));
    }
    auto handle = session.add_torrent(params);
    while (!handle.status().is_seeding)
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
}
