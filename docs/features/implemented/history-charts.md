# Build-time history charts

**Audience**: Contributors
**Scope**: Build-time PNG/SVG charts across relay, contact, network health, and network pressure pages.

Build-time charts across four page sets for 1M / 6M / 1Y / 5Y with no JavaScript:
relay throughput (over a write/read strip) and Running-flag uptime, summed
throughput and operator mean Running-flag uptime on contact pages, whole-network
throughput and uptime on the Network Health Dashboard, and daily network
pressure series (overload relay count, Guard count, HSDir count, and directory bytes
served) on the Network Pressure page. `allium/lib/charts/svg.py`
draws each chart as SVG text and records the same drawing calls. Colors and
type follow the 1aeo.com/blog charts (dark `#1e1e1e` canvas, DejaVu Sans).

PNG is the default, because Tor Browser's Safest level turns SVG off.
`charts/raster.py` replays the recorded calls with cairo at 2x (`--chart-scale`
1, 1.5 or 2; 2160 px wide, sharp on HiDPI screens) and writes the PNG itself.
By default every pixel is snapped to `raster.PALETTE`, 64 colors fixed in
advance: the charts' own named colors exactly, then the blended fills and edge
shades that cover the most pixels in real charts (`scripts/chart_palette.py`
picks them; `tests/unit/charts/test_raster.py` fails when a chart draws a color
the palette lacks). A 16 MB lookup table, built once before the page workers
fork, maps each pixel, a block of rows at a time so the work stays in the CPU
cache; the indexes are deflated (with zlib-ng when installed) into an 8-bit
palette PNG. In
~1,250 real charts 97.8% of pixels keep their exact color and 99% move by at
most 4 levels (of 255); a few antialiased edge pixels move further, so it looks
the same. `--chart-colors full` keeps every shade instead
(RGBA, every row "Up"-filtered with numpy).

Per chart at 2x with 4 workers busy: about 10.5 ms and 53 KB (full color: 10 ms
and 150 KB), against about 70 ms to rasterize the SVG text with CairoSVG at the
same size, and about 1 ms and 10 KB for SVG (`--chart-format svg`).

PNGs are cached in `allium/data/cache/charts` under a hash of their drawing calls
(`Svg.ops`, exactly what cairo replays; the SVG text rounds them to 0.1 px), the
scale and the colors, and hard-linked next to their page. A chart that did not
change since the last build is linked, not drawn: most 6M/1Y/5Y charts, and 1M
charts between Onionoo's 4-hourly points (about 85% of all charts an hour
apart). A hit keeps the file's modification time, so `rsync -a` and HTTP caches
see it unchanged. `ChartWriter.sweep()` then deletes what the build did not
use, so the cache holds one copy of the current charts (about 3.6 GB; about 11 GB
in full color); an SVG build (`--chart-format svg`) deletes all of them. The cache
folder is named after `raster.VERSION` (replay code, background, palette, cairo
version, fonts found), so a change there starts a fresh cache. On 4 cores a full build
takes about 5m30s with an empty cache, then about 1m30s-2m on later builds, as
Onionoo adds a few points to each history (SVG: about 2m; full-color 1x PNG
drawn by CairoSVG took 9m41s).

The cost is page weight: a relay page with all eight charts loads about 415 KB
of PNG (1.2 MB in full color) against 80 KB of SVG, and with JavaScript off (Tor
Browser's Safest) `loading="lazy"` is ignored, so all of it loads with the page.
Thumbnails use the same files: separate small thumbnails would cut the first
view with JavaScript on, but add bytes at Safest, where hidden `<img>`s load
anyway.

PNG needs cairocffi and numpy (`config/requirements.txt`, where zlib-ng makes
deflate ~4x faster) plus the cairo library, which pip cannot install
(`sudo apt install libcairo2 fonts-dejavu-core`, with the chart font;
Debian/Ubuntu's own python3 takes all of them from apt, see the README's PNG
charts section). `allium.py` checks before fetching anything
(`lib/optional_deps.py`): without them it writes SVG and prints the commands
that install them for the Python it runs on, at the start of the run and again
when the build finishes; an explicit `--chart-format png` prints them and stops.
With `--progress` it reports the cairocffi and numpy versions it found. Without
DejaVu Sans cairo draws the text in another font; `allium.py` warns when
fontconfig's `fc-match` is installed to check.

## Where they are written

- `allium/allium.py` builds one `ChartWriter` (`allium/lib/charts/render.py`) before forking when
  `/bandwidth` or `/uptime` data is loaded (`--apis all`, unless `--no-charts` is set). It holds the cached
  fingerprint maps (`operator_analysis.history_maps`) and the 1M family and
  peer write/read medians, which need every relay.
- `ChartWriter` produces four chart sets (`allium/lib/charts/render.py` and `allium/lib/site_generator.py`):
  1. **Relay pages** (`relay/<fp>/` or `charts/relay/<fp>/`): `_RelayPageRenderer.write` (`allium/lib/page_writer.py`) calls `ChartWriter.relay()` to write `bandwidth-<period>` and Running-flag `uptime-<period>`.
  2. **Contact pages** (`contact/<hash>/` or `charts/contact/<hash>/`): `_render_contact_variants` (`allium/lib/page_writer.py`) calls `ChartWriter.contact()` to write summed `bandwidth-<period>` (`_contact_bandwidth`) and operator mean Running-flag `uptime-<period>` (`_contact_uptime`).
  3. **Network Health** (`network/` beside `network-health.html`, or `charts/network/`): `generate_site()` (`allium/lib/site_generator.py`) calls `_write_network_history()` -> `ChartWriter.network()`, writing whole-network `bandwidth-<period>` and `uptime-<period>`.
  4. **Network Pressure** (`pressure/` beside `network-pressure.html`, or `charts/pressure/`): `generate_site()` (`allium/lib/site_generator.py`) calls `_write_pressure_charts()` -> `ChartWriter.pressure()`, fed by `allium/lib/pressure_history.py` and drawn by `allium/lib/charts/pressure.py`, writing daily `overload-<period>`, `guard-<period>`, `hsdir-<period>`, and `directory-<period>` (bytes served).
- By default (`--chart-layout beside`), charts land next to the page they belong to,
  so a page only references charts that were written. Each writer returns
  `{period: height}` maps (per chart type/name) so the page reserves every image's
  box before it loads.
- `--chart-layout charts` writes the same files to `charts/relay/<fingerprint>/`,
  `charts/contact/<hash>/`, `charts/network/`, and `charts/pressure/` instead (a folder only for a target
  with charts), so a host can serve them apart from the pages. Pages link
  them relative to their own folder (`../../charts/relay/<fingerprint>/bandwidth-1m.png`,
  `../charts/contact/<hash>/...` from a vanity-domain copy, `charts/network/...` from `network-health.html`,
  and `charts/pressure/...` from `network-pressure.html`), so the site still
  works from a subdirectory or `file://`.
- The page writer rebuilds `relay/` and `contact/` every run, which drops the
  charts beside those pages, and `allium/allium.py` calls `clear_chart_tree()` (`allium/lib/charts/render.py`)
  before every build to delete `charts/relay/`, `charts/contact/`, `charts/network/`, and `charts/pressure/`
  (`charts/` goes too unless it holds other files) plus the beside-page `network/` and `pressure/`
  directories (or stray files at those paths). `clear_chart_tree()` refuses symlinks so deleting cannot
  reach outside the output tree, and stops the build if a chart directory cannot be removed. A build
  so leaves only its own charts, in its own layout, whichever layout the last
  build used. A host that passes `--chart-layout charts` needs an allium with
  this option and this clear: an older one rejects the option, and leaves
  `charts/` behind after a switch back to `beside`.
- About 68k charts for the whole network: relay and contact charts are drawn in the existing forked page workers, while network and pressure charts are drawn in `generate_site()`.
- A section shows its first period; the thumbnails above it (four across the
  card's width) link to
  `#bandwidth-6m` and so on, and CSS `:target` swaps the chart in place, so no
  page is copied per period and no JavaScript runs. The thumbnails follow the
  charts in the HTML (the `~` selectors need that) but show above them, so the
  row stays in view when a click scrolls to the chart (keyboard and screen
  readers meet the chart first, then its thumbnails). `#1m`/`#6m`/`#1y`/`#5y` switch
  every chart on the page (empty `.chart-period` anchors placed before the
  chart sections, `chart_period_anchors`); a chart without that period keeps
  its default. On `network-pressure.html`, `chart_history(..., independent=true)` uses CSS radio controls per chart alongside `#1m`/`#6m`/`#1y`/`#5y` so changing one pressure chart keeps the other three's selections, still with zero JavaScript. These fragments are the deep links. On a relay page they land on
  the bandwidth chart card, past the bandwidth details above it: fixed offsets
  for the shortest details measured on every relay page (408 px from 992 px
  wide, 519 px below) put the card near the top, or up to about 280 px lower on
  a narrow phone, never past it. A relay page with only uptime charts does the
  same for the uptime card (366 / 580 px).
- `--no-charts` skips all charts; `--no-pressure-history` skips the CollecTor pressure-history backfill and reads cached `allium/data/cache/pressure_history.json`.

## Content rules

- Copy: `outcome.py` (subtitles), `identity.py` (`nickname · url host`, with
  the fingerprint's first 8 hex digits after a nickname that is `Unnamed` (in
  any case) or missing: `Unnamed · 0123ABCD… · url host`; for an operator its
  AROI domain, else its `url:` host, else its contact text, cut at a word when
  longer than 50 characters, and its relay count: `tor@kllx.eu · 64 relays`;
  relays without a contact, or with `none`, as the contact page treats them, are
  not an operator and get no chart),
  frozen role bands in `allium/lib/charts/data/role_ratio_bands.json` and whole-network
  bands in `allium/lib/charts/data/network_ratio_bands.json` (`bands.py`; do not
  recompute from the live dump).
- Subtitles state facts about what the panel draws, so they hold by
  construction. Throughput: `Write avg 48 Mbit/s (44% of advertised), peak 170
  Mbit/s Sep 16` (the share only up to 100%: a period's mean is compared with
  today's advertised bandwidth). Write/read: the overall ratio (of sums, as the
  census) and its band, the days above p98 and below p2 listed per side (as a
  count past three runs, when the line would not fit, or when a typical
  overall ratio has most days out of band), then `out with the
  family` / `out with other Guards` when that median was beyond p2–p98 on the
  relay's side on at least half of those days, or `family and peers stayed in`
  when it was inside p2–p98 on at least half of them (out the other way: neither).
- Write/read is judged only on days with enough traffic to compare: some read,
  and a mean of write and read of 50 KB/s or more, the band census's cut (also
  the family and peer medians'). Other days leave the write/read line, its red,
  the spike callout and the subtitle, and stay in the throughput panel; a relay
  under 50 KB/s all period says so instead of drawing a line or the medians.
- The strip's 0.5 / 1.0 / 1.5 grid lines keep plain labels; `p10–p90` and
  `>p98` are named inside their own bands (beside the grid label where a band
  is too thin to clear it).
- Each bandwidth period only shows its own window, ending at the bandwidth
  document's `relays_published`. Onionoo adds no points once a relay is out of
  the consensus: for a relay no longer running (an operator with none
  running), the time axis runs on to that end, so the outage shows as a gap
  rather than a line reaching the right edge. A running relay's history only
  lags Onionoo's by a day or so; its axis ends just past its last point,
  unless the history ended over two slots and a day earlier (a stale Onionoo
  block), which shows as a gap too.
- Uptime charts use Onionoo's own window (`uptime_utils.block_window`: one
  calendar period ending at the latest consensus, on Onionoo's slot grid, taken
  from the uptime document's `relays_published`). An offline relay's history
  stops at its last consensus; the window's slots after it are drawn as Onionoo
  counts them (the first holds its last hours in the consensus, the rest 0%),
  and the "Average" is the relay page's figure for the period. A block without
  a `factor` is read with the page's default, 1/999.
- Write/read is red where it leaves the role's p2–p98 band: the line's segments
  at an out-of-band day are drawn again in red, clipped to the strip beyond the
  band, so a day with no joined neighbour out on its side is a red tip, marked
  with a red dot too, as is a day less than 2 px past the band edge, where the
  red is only a sliver.
  A red line-and-dot legend entry, `Outside p2–p98`, explains them on the
  charts that draw them. A
  point with no neighbour to join (between gaps) is drawn as a short dash; at
  or just above 0 on the throughput and uptime panels (a slot with no traffic,
  or 0% up) it sits on the bottom edge rather than half under it.
- A relay that relays.py finds overloaded gets a legend entry with its newest
  counted report: `currently overloaded · last report Sep 29, 22:00 UTC`
  (just `overloaded · …` for a relay no longer running, whose verdict comes
  from its last descriptor).
- Family and peer medians are 1M only. A family's median is over the members
  of the relay's effective family (Onionoo's families are mutual declarations,
  so members can list different sets), and is drawn only when 3 or more members
  count: a member counts on the 1M days it has both directions averaging at
  least 50 KB/s, as for the peer median, and the line is drawn only on days
  with 3 or more members counted. The median includes the relay itself,
  so with two members it would be the mean of this relay and the other, moving
  half as far as this relay.
- Operator charts sum members on the most common sampling interval, on days
  each member has both directions (as its own chart does), compare write/read
  with the role whose members carried the most traffic in the period (named in
  the strip's title, `vs Exit+Guard band`), and are skipped for the group of
  relays without contact info. Onionoo gives a relay no 1Y (or 5Y) history when its
  shorter one holds it whole, so such a member is summed from that shorter
  history, averaged into the period's slots (whole slots only). Members'
  histories reach the newest day at different times, so the sum stops at the
  newest slot every member still reporting (within two slots) has reached; a
  member no longer running does not hold it back, as its end is a real drop.
- Contact uptime (`_contact_uptime`) averages members' Running-flag series
  (`Mean running flag`) and marks the newest `last_restarted` among the
  contact's relays.
- Network Health (`ChartWriter.network`) sums whole-network write and read in
  `Gbit/s` (excluding an incomplete trailing slot via `_without_partial_tail`)
  against `network_ratio_bands.json`, and plots whole-network mean Running-flag
  uptime with a lower `Relays counted` panel.
- Network Pressure (`ChartWriter.pressure`, `allium/lib/charts/pressure.py`,
  `allium/lib/pressure_history.py`) plots the daily overload relay count, `guard` flag
  count, `hsdir` flag count, and `directory` bytes served (`Gbit/s` from Tor
  Metrics `dirwrite`) against frozen May 2025–May 2026 `p10–p90` bands,
  leaving missing or incomplete days as gaps. Overload ticks lead with the
  relay count and follow with that count as a percent of the median publisher
  count in the period. The colored bands are the frozen share range and the
  10% line, drawn in relays using that same median.

## How to Verify

```bash
python3 allium/allium.py --help
pytest tests/unit/charts/
```
