use librqbit_bencode::{BencodeValueBorrowed, bencode_serialize_to_writer, from_bytes};
use librqbit_core::torrent_metainfo::torrent_from_bytes;
use librqbit_sha1_wrapper::{ISha1, Sha1};
use std::{env, fs, hint::black_box, time::Instant};

fn checksum(digest: [u8; 20]) -> u64 {
    digest.iter()
        .enumerate()
        .map(|(i, b)| (i as u64 + 1) * u64::from(*b))
        .sum()
}

fn main() {
    let args: Vec<_> = env::args().collect();
    let mode = args[1].as_str();
    let data = fs::read(&args[2]).unwrap();
    let count: usize = args[3].parse().unwrap();
    let encode = |value: &BencodeValueBorrowed<'_>| {
        let mut out = Vec::new();
        bencode_serialize_to_writer(value, &mut out).unwrap();
        out
    };
    let value = matches!(mode, "encode" | "decode").then(|| {
        let doc = from_bytes(&data).unwrap();
        assert_eq!(encode(&doc), data);
        doc
    });
    let run = || {
        let input = black_box(&data);
        if mode == "decode" {
            black_box(from_bytes::<BencodeValueBorrowed>(input).unwrap());
            input.len() as u64
        } else if mode == "encode" {
            black_box(encode(value.as_ref().unwrap())).len() as u64
        } else if mode == "hash" {
            let mut h = Sha1::new();
            h.update(input);
            checksum(h.finish())
        } else {
            let meta = torrent_from_bytes(input).unwrap();
            let info = meta.info.data.validate().unwrap();
            checksum(meta.info_hash.0) + info.iter_file_lengths().count() as u64
                + info.info().pieces.0.len() as u64
        }
    };
    black_box(run());
    let start = Instant::now();
    let sum: u64 = (0..count).map(|_| run()).sum();
    println!("{} {sum}", start.elapsed().as_nanos());
}
