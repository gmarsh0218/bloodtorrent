# Launch film

34 seconds, 1080p60, written in Blood and rendered with [Bloodshot](https://github.com/anomalyco/bloodshot).

```sh
video/render.sh path/to/bloodshot   # writes target/launch.mp4
```

[launch.blood](launch.blood) is the whole film, soundtrack included. Its clock is a list of constants at the top.

- **Benchmarks** are the medians for 4 peers in
  [loopback.csv](../benchmarks/results/0.0.21/loopback.csv), measured with Blood 0.0.21. The first race runs
  in real time. How the squares fill up between the start and the measured end is drawn, not measured.
  After recording another version, change the constants under "Measured".
- **The terminal** is a real `bt-tui` session, recorded from its screen in `assets/session.txt` and played
  about six times faster. It downloaded four torrents from 15 local `bt` peers, limited to 11 MB/s.
- **The drop** in `assets/drop.png` is `assets/icon.svg` without its background.
