# Launch film

53 seconds, 1080p60, written in Blood and rendered with [Bloodshot](https://github.com/anomalyco/bloodshot).

```sh
video/render.sh path/to/bloodshot   # writes target/launch.mp4
```

[launch.blood](launch.blood) is the whole film, soundtrack included. Its clock is a list of constants at the top.

- **Benchmarks** are the medians for 4 peers in
  [loopback.csv](../benchmarks/results/0.0.21/loopback.csv), measured with Blood 0.0.21. The first race runs
  in real time. How the squares fill up between the start and the measured end is drawn, not measured.
  After recording another version, change the constants under "Measured".
- **The bad network** is the 100 ms, 0.5% loss profile in
  [wan.csv](../benchmarks/results/0.0.21/wan.csv), in real time. It is a tie: rqbit is 0.02 s ahead.
- **The lookup** is a drawing of how the DHT works, not a recording.
- **The repair** was run for real: `bt` downloaded a 50 MiB file of 204 pieces, one byte was changed in
  pieces 41, 97 and 158, and the next run printed the two lines shown and fetched three pieces.
- **The refusal** is what `blood check` prints when line 40 is added to `pkg/bencode/bencode.blood`.
- **The terminal** is a real `bt-tui` session, recorded from its screen in `assets/session.txt` and played
  about six times faster. It downloaded four torrents from 15 local `bt` peers, limited to 11 MB/s.
- **The drop** in `assets/drop.png` is `assets/icon.svg` without its background.
