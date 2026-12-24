const { versions, repo } = JSON.parse(document.getElementById("data").textContent)

const OURS = "bloodtorrent"
const RIVALS = {
  rqbit: { tab: "Rust", name: "rqbit" },
  libtorrent: { tab: "C++", name: "libtorrent" },
  "lt-python": { tab: "Python", name: "libtorrent-py" },
  bencodepy: { tab: "pure Python", name: "BencodePy" },
}
const seconds = v => v < 1 ? `${(v * 1000).toFixed(0)} ms` : `${v.toFixed(2)} s`
const micros = v => v < 1 ? `${(v * 1000).toFixed(0)} ns` : v < 1000 ? `${v.toFixed(v < 10 ? 2 : 1)} µs` : `${(v / 1000).toFixed(v < 1e4 ? 2 : 1)} ms`
const mib = v => `${v.toFixed(v < 100 ? 1 : 0)} MiB`
const FASTER = ["faster", "slower"], LESS = ["less", "more"]
// `job` finishes the sentence "2× faster than rqbit at …".
const SUITES = {
  parse: { tab: "parse", unit: micros, words: FASTER, input: "torrent file", job: "at reading a torrent file",
    note: "reads the file, checks it and computes the info hash." },
  decode: { tab: "decode", unit: micros, words: FASTER, input: "bencode", job: "at decoding bencode",
    note: "TorA to TorE are BencodePy’s own benchmark files." },
  encode: { tab: "encode", unit: micros, words: FASTER, input: "bencode", job: "at encoding bencode",
    note: "writes a decoded value back out, byte for byte the same." },
  hash: { tab: "SHA-1", unit: v => `${(v / 1024).toFixed(2)} GiB/s`, words: FASTER, input: "piece size", job: "at hashing pieces",
    note: "libtorrent’s Python bindings have no hasher of their own." },
  loopback_disk: { tab: "on disk", unit: seconds, words: FASTER, input: "128 MiB from", job: "at putting 128 MiB on disk",
    note: "from launch until the file is synced to disk, with no network delay. the disk stalled for a second or more now and then, for every client." },
  loopback_verified: { tab: "verified", unit: seconds, words: FASTER, input: "128 MiB from", job: "at downloading and verifying 128 MiB",
    note: "from launch until the client says it has every piece, before the disk has caught up. libtorrent’s clients here do not say." },
  loopback_memory: { tab: "memory", unit: mib, words: LESS, input: "128 MiB from", job: "to download 128 MiB", thing: "memory",
    note: "the most memory the process held at once." },
  wan_disk: { tab: "on disk", unit: seconds, words: FASTER, input: "round trip", job: "at putting 32 MiB from 64 peers on disk",
    note: "2 Gbit/s links. mixed paths are 10, 40 and 100 ms, losing 0, 0.1 and 0.5% of packets." },
  wan_verified: { tab: "verified", unit: seconds, words: FASTER, input: "round trip", job: "at downloading and verifying 32 MiB from 64 peers",
    note: "until the client says it has every piece, before the disk has caught up. libtorrent’s clients here do not say." },
  wan_memory: { tab: "memory", unit: mib, words: LESS, input: "round trip", job: "to download 32 MiB from 64 peers", thing: "memory",
    note: "the most memory the process held at once." },
}
const TITLES = { memory: "in memory", downloads: "downloads", networks: "slow networks" }

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag)
  for (const [key, value] of Object.entries(props)) {
    if (key in node && key !== "list") node[key] = value
    else node.setAttribute(key, value)
  }
  node.append(...children)
  return node
}

function link(href, text) {
  const a = el("a", { href }, text)
  a.insertAdjacentHTML("beforeend", '<svg class="out" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M2.25 9.75 9.5 2.5M4.25 2.25h5.5v5.5"/></svg>')
  return a
}

const times = r => `${r >= 100 ? Math.round(r).toLocaleString("en") : r.toFixed(r >= 10 ? 1 : 2)}×`

function verdict({ ratio, even }, [better, worse]) {
  if (even) return { kind: "even", text: "even" }
  return ratio > 1 ? { kind: "won", text: `${times(ratio)} ${better}` } : { kind: "lost", text: `${times(1 / ratio)} ${worse}` }
}

// Ordered dithering, as in halftone print: sparse on the left, solid on the right.
const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5]
function pour(canvas, ratio, won) {
  const box = canvas.getBoundingClientRect(), dot = 2
  const w = canvas.width = Math.max(1, Math.round(box.width / dot)), h = canvas.height = Math.round(box.height / dot)
  const c = canvas.getContext("2d")
  const ours = Math.max(1, Math.round(w * Math.min(1, 1 / ratio)))
  // Where we take longer, the part past the rival is grey.
  const red = ratio < 1 ? Math.round(w * ratio) : ours
  for (let x = 0; x < ours; x++) for (let y = 0; y < h; y++) {
    const flow = .5 + .5 * x / ours + .17 * Math.sin(x / 9 + y / 2.4) * Math.sin(x / 23 - y / 3)
    const on = flow * 16 > BAYER[y % 4 * 4 + x % 4]
    c.fillStyle = x >= red ? (on && (x + y) % 3 ? "#6f6f6f" : "#242424") : on ? "#dc1f3a" : "#5c0f1b"
    c.fillRect(x, y, 1, 1)
  }
}

function tabs(host, label, options, current, pick) {
  host.setAttribute("role", "tablist")
  host.setAttribute("aria-label", label)
  host.replaceChildren(...options.map(([id, text]) =>
    el("button", { type: "button", role: "tab", ariaSelected: String(id === current), tabIndex: id === current ? 0 : -1,
      onclick: () => choose(id) }, text)))
  const choose = id => {
    pick(id)
    host.querySelector("[aria-selected=true]").focus({ preventScroll: true })
  }
  host.onkeydown = e => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key]
    if (!step) return
    e.preventDefault()
    const at = options.findIndex(([id]) => id === current)
    choose(options[(at + step + options.length) % options.length][0])
  }
}

function chart(rows, suite, ours, rival) {
  const { unit, words, input } = SUITES[suite]
  const head = el("div", { className: "head", ariaHidden: "true" }, el("span", {}, input),
    el("span", { className: "who" }, el("b", {}, ours.name), el("span", {}, rival.name, el("span", { className: "full" }, " (100%)"))),
    el("span"), el("span", { className: "num ours" }, ours.short), el("span", { className: "num" }, rival.short))
  const list = el("ul", { className: "rows" }, ...rows.map(row => {
    const result = row.versus[rival.id], said = verdict(result, words)
    const track = el("span", { className: "track", ariaHidden: "true" }, el("canvas"))
    if (result.ratio < 1) {
      const mark = el("i")
      mark.style.left = `calc(${result.ratio * 100}% - 1px)`
      track.append(mark)
    }
    return el("li", { className: "row" }, el("span", {}, row.input), track,
      el("span", { className: `num gain ${said.kind}` }, said.text),
      el("span", { className: "num", "data-who": ours.short }, unit(row.clients[ours.id])),
      el("span", { className: "num theirs", "data-who": rival.short }, unit(row.clients[rival.id])))
  }))
  const draw = () => list.querySelectorAll("canvas").forEach((canvas, i) => pour(canvas, rows[i].versus[rival.id].ratio))
  return { nodes: [head, list], draw }
}

function table(rows, suite) {
  const { unit, input } = SUITES[suite], best = suite === "hash" ? Math.max : Math.min
  const ids = Object.keys(rows[0].clients)
  return el("div", { className: "scroll", tabIndex: 0, role: "region", ariaLabel: "All clients" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, input),
      ...ids.map(id => el("th", { scope: "col" }, RIVALS[id]?.name ?? id)))),
    el("tbody", {}, ...rows.map(row => {
      const top = best(...Object.values(row.clients))
      return el("tr", {}, el("th", { scope: "row" }, row.input),
        ...ids.map(id => el("td", { className: row.clients[id] === top ? "best" : "" }, unit(row.clients[id]))))
    }))))
}

const median = list => {
  const s = [...list].sort((a, b) => a - b), m = s.length >> 1
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

function summary(rows, suite, rivalId, rivalName) {
  const { words, job, thing } = SUITES[suite]
  const results = rows.map(r => r.versus[rivalId])
  const mid = median(results.map(r => r.ratio)), up = mid >= 1
  const count = { won: 0, even: 0, lost: 0 }
  for (const r of results) count[verdict(r, words).kind]++
  // No headline for a difference that most rows do not show.
  const close = Math.abs(Math.log(mid)) < .03 || count.even > results.length / 2
  const tally = [[count.won, words[0]], [count.even, "even"], [count.lost, words[1]]]
    .filter(([n]) => n).map(([n, word]) => `${word} on ${n}`).join(", ")
  const stamp = el("span", { className: up && !close ? "stamp" : "stamp muted" }, close ? "even" : times(up ? mid : 1 / mid))
  const than = close ? ` with ${rivalName}` : ` ${words[up ? 0 : 1]} ${thing ? `${thing} ` : ""}than ${rivalName}`
  return [el("p", {}, stamp, `${than} ${job}, on the median row.`), el("p", {}, `with Blood ${version.blood}: ${tally}.`)]
}

let version = versions.find(v => v.blood === location.hash.slice(1)) ?? versions[0]
const redraws = new Map()

function band(section) {
  const suites = section.dataset.suites.split(" ")
  const state = { suite: suites[0], rival: "rqbit" }
  const rail = el("div", { className: "rail" }), suiteTabs = el("div", { className: "tabs" }), rivalTabs = el("div", { className: "tabs" })
  const view = el("div"), body = el("div", { className: "body" }, el("div", { className: "bar-top" }, suiteTabs, rivalTabs), view)
  section.append(rail, body)
  const render = () => {
    // A version may not have every suite yet.
    const present = suites.filter(id => version.suites[id].length)
    section.hidden = !present.length
    if (!present.length) return redraws.delete(section)
    if (!present.includes(state.suite)) state.suite = present[0]
    const rows = version.suites[state.suite]
    const rivals = Object.keys(RIVALS).filter(id => id in rows[0].versus)
    if (state.rival !== "all" && !rivals.includes(state.rival)) state.rival = rivals[0]
    tabs(suiteTabs, "Benchmark", present.map(id => [id, SUITES[id].tab]), state.suite, id => { state.suite = id; render() })
    tabs(rivalTabs, "Compare with", [...rivals.map(id => [id, RIVALS[id].tab]), ["all", "all"]], state.rival, id => { state.rival = id; render() })
    const note = el("p", { className: "note" }, SUITES[state.suite].note)
    const shown = state.rival === "all" ? "rqbit" : state.rival
    rail.replaceChildren(el("h2", {}, TITLES[section.id]), ...summary(rows, state.suite, shown, RIVALS[shown].name))
    if (state.rival === "all") {
      redraws.delete(section)
      view.replaceChildren(table(rows, state.suite), note)
      return
    }
    const { tab, name } = RIVALS[state.rival]
    const { nodes, draw } = chart(rows, state.suite, { id: OURS, name: OURS, short: "Blood" },
      { id: state.rival, name, short: tab === "pure Python" ? "Python" : tab })
    view.replaceChildren(...nodes, note)
    draw()
    redraws.set(section, draw)
  }
  return { render, compareWith(rival) { state.rival = rival; render() } }
}

// The same client built with an older Blood, which took turns with this version's build.
function between(section) {
  const names = { parse: "parse", decode: "decode", encode: "encode", hash: "SHA-1", loopback_disk: "on disk", loopback_verified: "verified", loopback_memory: "memory", wan_verified: "slow networks" }
  const state = { suite: "parse", old: null }
  const rail = el("div", { className: "rail" }), suiteTabs = el("div", { className: "tabs" }), oldTabs = el("div", { className: "tabs" }), view = el("div")
  section.append(rail, el("div", { className: "body" }, el("div", { className: "bar-top" }, suiteTabs, oldTabs), view))
  const render = () => {
    const olds = Object.keys(version.older), now = version.blood
    section.hidden = !olds.length
    if (!olds.length) return redraws.delete(section)
    if (!olds.includes(state.old)) state.old = olds[0]
    if (!version.older[state.old][state.suite].length) state.suite = "parse"
    const rows = version.older[state.old][state.suite]
    tabs(suiteTabs, "Benchmark", Object.entries(names).filter(([id]) => version.older[state.old][id].length), state.suite, id => { state.suite = id; render() })
    tabs(oldTabs, "Older version", olds.map(id => [id, id]), state.old, id => { state.old = id; render() })
    oldTabs.hidden = olds.length < 2
    rail.replaceChildren(el("h2", {}, `since Blood ${state.old}`), ...summary(rows, state.suite, state.old, `the build with Blood ${state.old}`))
    const { nodes, draw } = chart(rows, state.suite, { id: OURS, name: `Blood ${now}`, short: now }, { id: state.old, name: state.old, short: state.old })
    view.replaceChildren(...nodes, el("p", { className: "note" }, "bloodtorrent built with each version, taking turns in the same run."))
    draw()
    redraws.set(section, draw)
  }
  return { render }
}

const bands = [...document.querySelectorAll("section[data-suites]")].map(band)
bands.push(between(document.getElementById("versions-compared")))
function show(id) {
  version = versions.find(v => v.blood === id)
  tabs(document.getElementById("versions"), "Blood version", versions.map(v => [v.blood, `Blood ${v.blood}`]), id, next => {
    history.replaceState(null, "", `#${next}`)
    show(next)
  })
  const date = new Date(`${version.date}T00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })
  const facts = { measured: date, on: version.cpu.replace(/ \d+-Core Processor/, ""), commit: version.commit, clang: version.clang, "failed downloads": version.failed }
  document.getElementById("setup").replaceChildren(...Object.entries(facts).map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, String(v)))))
  document.getElementById("links").replaceChildren(
    ...[["library", "in memory", "parse"], ["loopback", "downloads", "loopback_disk"], ["wan", "slow networks", "wan_disk"]]
      .filter(([, , suite]) => version.suites[suite].length).map(([file, text]) => link(`results/${id}/${file}.csv`, `${text} CSV`)),
    ...(repo ? [link(repo, "GitHub")] : []))
  bands.forEach(band => band.render())
}
show(version.blood)
document.getElementById("footer").append("design after ", el("a", { href: "https://blood-lang.org" }, "blood-lang.org"))

for (const a of document.querySelectorAll("[data-rival]")) a.addEventListener("click", () => bands.forEach(band => band.compareWith?.(a.dataset.rival)))

let wait
addEventListener("resize", () => {
  clearTimeout(wait)
  wait = setTimeout(() => redraws.forEach(draw => draw()), 120)
})
