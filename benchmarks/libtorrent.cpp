#include <libtorrent/bencode.hpp>
#include <libtorrent/bdecode.hpp>
#include <libtorrent/hasher.hpp>
#include <libtorrent/torrent_info.hpp>
#include <chrono>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>

namespace lt = libtorrent;

std::uint64_t checksum(lt::sha1_hash const& digest) {
    std::uint64_t sum = 0;
    for (int i = 0; i < 20; ++i) sum += (i + 1) * digest[i];
    return sum;
}

int main(int argc, char** argv) {
    if (argc != 4) return 1;
    std::string const mode(argv[1]);
    std::ifstream file(argv[2], std::ios::binary);
    if (!file) return 1;
    std::string const data(std::istreambuf_iterator<char>{file}, {});
    auto const count = std::stoull(argv[3]);
    lt::span<char const> input(data);
    lt::entry value;
    auto encode = [&] {
        std::string out;
        lt::bencode(std::back_inserter(out), value);
        return out;
    };
    if (mode == "decode" || mode == "encode") {
        value = lt::bdecode(input);
        if (encode() != data) return 1;
    }
    auto run = [&]() -> std::uint64_t {
        if (mode == "decode") return lt::bdecode(input).data_section().size();
        if (mode == "encode") return encode().size();
        if (mode == "hash") return checksum(lt::hasher(input).final());
        lt::torrent_info const meta(input, lt::from_span);
        return checksum(meta.info_hashes().v1) + meta.num_files() + 20 * meta.num_pieces();
    };
    run();
    using namespace std::chrono;
    auto const start = steady_clock::now();
    std::uint64_t sum = 0;
    for (std::uint64_t i = 0; i < count; ++i) sum += run();
    auto const elapsed = duration_cast<nanoseconds>(steady_clock::now() - start);
    std::cout << elapsed.count() << ' ' << sum << '\n';
}
