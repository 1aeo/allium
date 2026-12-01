"""SVG history charts: drawing helpers and the relay / operator chart writer."""

import os
import re
import errno
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from allium.lib.charts.bands import CATALOG, bands_for_role, census_footnote
from allium.lib.charts.render import (
    CHARTS_DIR, CREDIT, LEFT, PLOT_WIDTH, WIDTH, bandwidth_chart, clear_chart_tree, uptime_chart,
)
from allium.lib.charts.svg import (
    BLUE, CALLOUT_BG, GREEN, MUTED, RED, TEXT, Panel, Svg, date_ticks, nice_ticks, text_width,
)
from allium.lib.stability_utils import compute_relay_stability

from .fixtures import DAY, OVERLOADED, SPIKE, T0, decode, history, needs_png, relay, writer


def texts(path):
    """The chart's text lines (double spaces are written as no-break spaces)."""
    return [t.text.replace("\xa0", " ") for t in ET.parse(path).iter("{http://www.w3.org/2000/svg}text")]


def texts_of(svg):
    """``texts`` of an in-memory chart."""
    root = ET.fromstring(svg.document())
    return [t.text.replace("\xa0", " ") for t in root.iter("{http://www.w3.org/2000/svg}text")]


def height(path):
    return int(ET.parse(path).getroot().get("height"))


def test_svg_generation_does_not_create_an_unwritable_optional_cache(tmp_path, monkeypatch):
    from allium.lib.charts import render
    cache = tmp_path / "read-only-parent" / "cache"
    real_makedirs = os.makedirs

    def refuse_cache(path, *args, **kwargs):
        if os.fspath(path) == str(cache):
            raise PermissionError("optional cache is not writable")
        return real_makedirs(path, *args, **kwargs)

    monkeypatch.setattr(render.os, "makedirs", refuse_cache)
    charts = writer([], {}, image_format="svg", cache_dir=str(cache))
    drawing = Svg(100).finish(40)
    assert charts._save(str(tmp_path / "out"), "chart", lambda: drawing) == 40
    charts.sweep()
    assert (tmp_path / "out" / "chart.svg").is_file()
    assert not cache.exists()


def test_svg_write_replaces_a_link_without_overwriting_its_target(tmp_path):
    outside = tmp_path / "outside.svg"
    outside.write_text("user data", encoding="utf-8")
    output = tmp_path / "chart.svg"
    output.symlink_to(outside)
    charts = writer([], {}, cache_dir=str(tmp_path / "cache"))
    drawing = Svg(100).finish(40)
    assert charts._save(str(tmp_path), "chart", lambda: drawing) == 40
    assert outside.read_text(encoding="utf-8") == "user data"
    assert not output.is_symlink()
    assert output.read_text(encoding="utf-8") == drawing.document()


def test_png_cache_write_does_not_follow_legacy_temporary_symlink(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    output = tmp_path / "chart.png"
    charts._png(drawing, str(output))
    cached = next(cache.glob("*.png"))
    cached.unlink()
    outside = tmp_path / "outside"
    outside.write_bytes(b"user data")
    legacy_partial = cache / (cached.name + "." + str(os.getpid()))
    legacy_partial.symlink_to(outside)

    charts._png(drawing, str(output))

    assert outside.read_bytes() == b"user data"
    assert output.read_bytes() == b"generated png"
    assert legacy_partial.is_symlink()


def test_png_cache_hit_refuses_a_symlink_to_unrelated_content(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    output = tmp_path / "chart.png"
    charts._png(drawing, str(output))
    cached = next(cache.glob("*.png"))
    cached.unlink()
    outside = tmp_path / "outside"
    outside.write_bytes(b"private data")
    cached.symlink_to(outside)

    with pytest.raises(OSError, match="symbolic link"):
        charts._png(drawing, str(output))

    assert outside.read_bytes() == b"private data"
    assert output.read_bytes() == b"generated png"


def test_failed_png_copy_preserves_previous_output_and_cleans_temporary(tmp_path, monkeypatch):
    from allium.lib.charts import render
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    charts._png(drawing, str(tmp_path / "seed.png"))
    output = tmp_path / "chart.png"
    output.write_bytes(b"last-known-good")

    def cross_device(*args, **kwargs):
        raise OSError(errno.EXDEV, "different filesystems")

    def fail_during_copy(source, destination, *args, **kwargs):
        if hasattr(destination, "write"):
            destination.write(b"partial")
        else:
            with open(destination, "wb") as handle:
                handle.write(b"partial")
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(render.os, "link", cross_device)
    monkeypatch.setattr(render.shutil, "copy2", fail_during_copy)
    monkeypatch.setattr(render.shutil, "copyfileobj", fail_during_copy)
    with pytest.raises(OSError, match="disk full"):
        charts._png(drawing, str(output))

    assert output.read_bytes() == b"last-known-good"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_png_publication_keeps_hardlink_and_cross_device_mtime(tmp_path, monkeypatch):
    from allium.lib.charts import render
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    charts._png(drawing, str(tmp_path / "seed.png"))
    cached = next(cache.glob("*.png"))
    os.utime(cached, ns=(1_000_000_000, 1_000_000_000))
    output = tmp_path / "chart.png"
    output.write_bytes(b"old")
    charts._png(drawing, str(output))
    assert output.stat().st_ino == cached.stat().st_ino
    assert output.stat().st_mtime_ns == cached.stat().st_mtime_ns

    def cross_device(*args, **kwargs):
        raise OSError(errno.EXDEV, "different filesystems")

    monkeypatch.setattr(render.os, "link", cross_device)
    # A cross-filesystem destination cannot already be the cache's own inode.
    output.unlink()
    output.write_bytes(b"previous copied chart")
    charts._png(drawing, str(output))
    assert output.read_bytes() == b"generated png"
    assert output.stat().st_mtime_ns == cached.stat().st_mtime_ns
    assert list(tmp_path.glob(".*.tmp")) == []


def test_existing_png_cache_hardlink_does_not_leave_a_noop_rename_temporary(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    output = tmp_path / "chart.png"
    charts._png(drawing, str(output))
    before = output.stat()
    charts._png(drawing, str(output))
    assert output.stat().st_ino == before.st_ino
    assert output.stat().st_mtime_ns == before.st_mtime_ns
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize('deny_cleanup', [False, True])
def test_concurrent_cache_link_publication_remains_successful(tmp_path, monkeypatch, caplog, deny_cleanup):
    from allium.lib.file_io_utils import DirectoryHandle
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    output = tmp_path / "chart.png"
    original_replace = DirectoryHandle.replace
    original_unlink = DirectoryHandle.unlink
    raced = []

    def another_writer_publishes_first(directory, source, destination):
        if destination == output.name and not raced:
            raced.append(True)
            directory.link_from(directory, source, destination)
        original_replace(directory, source, destination)

    monkeypatch.setattr(DirectoryHandle, "replace", another_writer_publishes_first)
    if deny_cleanup:
        def deny_retained_link_cleanup(directory, name):
            if raced:
                raise PermissionError('permissions changed after publication')
            return original_unlink(directory, name)
        monkeypatch.setattr(DirectoryHandle, "unlink", deny_retained_link_cleanup)
    charts._png(drawing, str(output))
    assert raced
    assert output.read_bytes() == b"generated png"
    assert output.stat().st_ino == next(cache.glob("*.png")).stat().st_ino
    if deny_cleanup:
        assert len(list(tmp_path.glob(".*.tmp"))) == 1
        assert 'Published PNG' in caplog.text
    else:
        assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize("after_publish", ["permission_denied", "reused_name"])
def test_published_png_no_longer_owns_its_temporary_name(tmp_path, monkeypatch, after_publish):
    from allium.lib.file_io_utils import DirectoryHandle
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated png")
    drawing = Svg(100).finish(40)
    charts._png(drawing, str(tmp_path / "seed.png"))
    output = tmp_path / "chart.png"
    output.write_bytes(b"previous")
    original_replace, original_unlink = DirectoryHandle.replace, DirectoryHandle.unlink
    published = []

    def publish_then_change(directory, source, destination):
        original_replace(directory, source, destination)
        if destination == output.name:
            published.append(directory.path / source)
            if after_publish == "reused_name":
                descriptor = directory.open(source, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                try:
                    os.write(descriptor, b"another writer")
                finally:
                    os.close(descriptor)

    def deny_cleanup_after_publication(directory, name):
        if published and after_publish == "permission_denied":
            raise PermissionError(errno.EACCES, "directory permissions changed after publication")
        return original_unlink(directory, name)

    monkeypatch.setattr(DirectoryHandle, "replace", publish_then_change)
    monkeypatch.setattr(DirectoryHandle, "unlink", deny_cleanup_after_publication)
    charts._png(drawing, str(output))
    assert output.read_bytes() == b"generated png"
    assert len(published) == 1
    if after_publish == "reused_name":
        assert published[0].read_bytes() == b"another writer"


def test_relay_charts_carry_identity_title_legend_and_footnote(tmp_path):
    """A relay's bandwidth chart carries its identity, titles, legend entries, date labels and census footnote, and
    its uptime chart the page's average; each written chart's height comes back with its period."""
    charts = writer([relay("A")], {"A": history([100 + i for i in range(30)])}, {"A": [999] * 180})
    # Each drawn period comes with its chart's height, so the page can reserve the image's box.
    assert charts.relay(relay("A"), str(tmp_path)) == ({"1m": height(tmp_path / "bandwidth-1m.svg")},
                                                       {"1m": height(tmp_path / "uptime-1m.svg")})
    assert sorted(os.listdir(tmp_path)) == ["bandwidth-1m.svg", "uptime-1m.svg"]
    lines = texts(tmp_path / "bandwidth-1m.svg")
    for line in ("relayA  ·  example.com", "Throughput · last 30 days  ·  Guard", "Write (outbound)",
                 "Advertised  2 Mbit/s", "Last restarted  Sep 10", "Write / read · last 30 days  ·  Guard",
                 "This relay", "Typical  1.01–1.17  ·  p10–p90", "Sep 8", "4,444 Guards · baseline 15 Aug 2026"):
        assert line in lines
    assert "Outside p2–p98" not in lines  # nothing red to explain
    assert "Average 100.0%  ·  Onionoo Running flag" in texts(tmp_path / "uptime-1m.svg")


def test_every_chart_credits_1aeo_bottom_right(tmp_path):
    """Relay bandwidth and uptime charts and an operator's chart, with and without the date-axis caption, end on
    the credit: right-aligned to the canvas margin, on the footnote's line clear of it, inside the chart."""
    month, six_months = history([100] * 30), history([100] * 60, key="6_months", first="2026-08-01 12:00:00")
    charts = writer([relay("A"), relay("B")], {"A": {k: dict(month[k], **six_months[k]) for k in month},
                                               "B": history([100] * 30)}, {"A": [999] * 180})
    (tmp_path / "relay").mkdir()
    charts.relay(relay("A"), str(tmp_path / "relay"))
    charts.contact([0, 1], str(tmp_path))
    paths = [tmp_path / "relay" / name for name in ("bandwidth-1m.svg", "bandwidth-6m.svg", "uptime-1m.svg")]
    assert "6M · 1-day" in texts(paths[1])
    for path in paths + [tmp_path / "bandwidth-1m.svg"]:
        lines = list(ET.parse(path).iter("{http://www.w3.org/2000/svg}text"))
        credit = lines[-1]
        assert credit.text == CREDIT and credit.get("text-anchor") == "end"
        assert float(credit.get("x")) == WIDTH - 12 and float(credit.get("y")) < height(path)
        footnote = [line for line in lines if line.text.endswith("baseline 15 Aug 2026")]
        assert bool(footnote) == path.name.startswith("bandwidth")
        if footnote:  # the census footnote, on the left of the same line
            assert footnote[0].get("y") == credit.get("y")
    # The longest census footnote still clears the credit.
    widest = max(text_width(census_footnote(bands_for_role(role)), 11) for role in CATALOG["roles"])
    assert 12 + widest + 24 < WIDTH - 12 - text_width(CREDIT, 11)


def test_an_unnamed_relays_charts_name_its_fingerprint(tmp_path):
    """An Unnamed relay's bandwidth and uptime charts give its fingerprint's first 8 digits before its url host, and
    the line fits the plot."""
    fp = "0123ABCD" + "F" * 32
    unnamed = relay(fp, nickname="Unnamed", contact="url:https://tor-relays.example-operator-collective.org")
    writer([unnamed], {fp: history([100] * 30)}, {fp: [999] * 180}).relay(unnamed, str(tmp_path))
    for name in ("bandwidth-1m.svg", "uptime-1m.svg"):
        line = texts(tmp_path / name)[0]
        assert line == "Unnamed · 0123ABCD…  ·  tor-relays.example-operator-collective.org"
        assert text_width(line, 15, bold=True) <= PLOT_WIDTH


def test_uptime_chart_of_a_stopped_history_shows_the_pages_average(tmp_path):
    # 150 slots from the window's start, then the relay went offline: Onionoo counts the last 36 slots as down
    charts = writer([relay("A")], {"A": history([100 + i for i in range(30)])}, {"A": [999] * 150},
                    uptime_first="2026-08-30 14:00:00")
    charts.relay(relay("A"), str(tmp_path))
    assert "Average 80.6%  ·  Onionoo Running flag" in texts(tmp_path / "uptime-1m.svg")  # 150 of 186 slots


@needs_png
def test_png_charts_are_drawn_at_twice_their_size_and_reused_from_the_cache(tmp_path):
    first, second, third, root = (tmp_path / name for name in ("first", "second", "third", "cache"))
    for directory in (first, second, third):
        directory.mkdir()
    (root / "0123456789abcdef").mkdir(parents=True)  # cached by another drawing version: never hit again
    (root / "notes").mkdir()  # not a drawing version: left alone
    history_a = {"A": history([100 + i for i in range(30)])}
    charts = writer([relay("A")], history_a, {"A": [999] * 180}, "png", str(root))
    assert sorted(os.listdir(root)) == sorted([os.path.basename(charts.cache), "notes"])
    bandwidth, uptime = charts.relay(relay("A"), str(first))
    assert sorted(os.listdir(first)) == ["bandwidth-1m.png", "uptime-1m.png"]
    # Twice the page's size, sharp on HiDPI screens, in the 64-color palette (3 channels once decoded).
    assert decode((first / "bandwidth-1m.png").read_bytes()).shape == (2 * bandwidth["1m"], 2160, 3)
    # The next build links charts that did not change instead of drawing them again, and keeps their
    # modification time so rsync and HTTP caches see them unchanged.
    os.utime(first / "bandwidth-1m.png", (1, 1))
    charts = writer([relay("A")], history_a, {"A": [999] * 180}, "png", str(root))
    charts.raster = SimpleNamespace(png=lambda *args: 1 / 0)
    assert charts.relay(relay("A"), str(second)) == (bandwidth, uptime)
    hit = os.stat(second / "bandwidth-1m.png")
    assert hit.st_ino == os.stat(first / "bandwidth-1m.png").st_ino and hit.st_mtime == 1
    assert hit.st_atime >= charts.started - 60  # marked as used, so sweep() keeps it
    # A page written again in place (the sequential retry after a worker died) replaces its links:
    # a different chart there must not be written through the old link into the cache.
    changed = writer([relay("A")], {"A": history([200 + i for i in range(30)])}, {"A": [500] * 180}, "png", str(root))
    cache = root / os.path.basename(changed.cache)
    before = {path: path.read_bytes() for path in cache.iterdir()}
    assert list(changed.relay(relay("A"), str(second))[0]) == ["1m"]
    assert all(path.read_bytes() == data for path, data in before.items())
    # sweep() keeps what this build used and drops the rest; an SVG build uses none of it.
    stale = cache / "stale.png"
    stale.touch()
    os.utime(stale, (0, 0))
    changed.sweep()
    assert len(os.listdir(cache)) == 4 and not stale.exists()
    # --chart-scale 1.5 draws 1620 px wide and --chart-colors full writes RGBA. Each option is part of each
    # file's key: neither reuses the 2x, 64-color PNG of this drawing cached above.
    for scale, colors, width, channels in ((1.5, "64", 1620, 3), (2, "full", 2160, 4)):
        options = writer([relay("A")], history_a, {"A": [999] * 180}, "png", str(root), scale=scale, colors=colors)
        bandwidth, _uptime = options.relay(relay("A"), str(third))
        assert decode((third / "bandwidth-1m.png").read_bytes()).shape == (
            round(scale * bandwidth["1m"]), width, channels)
    writer([relay("A")], history_a, cache_dir=str(root)).sweep()
    assert os.listdir(root) == ["notes"]


@needs_png
def test_a_png_is_drawn_from_its_own_drawing_not_one_with_the_same_svg_text(tmp_path):
    """The SVG text rounds to 0.1 px and the PNG is drawn at full precision: two charts whose text matches
    (e.g. restarts minutes apart on a 1Y chart) must not share a cached PNG, or builds vary."""
    charts = writer([], {}, image_format="png", cache_dir=str(tmp_path / "cache"))
    for y in (60.01, 60.04):  # both written as y2="60.0"
        svg = Svg(100)
        svg.line(10, 20, 90, y, GREEN, 4)
        charts._save(str(tmp_path), "chart-%g" % y, svg.finish, 100)
        assert (tmp_path / ("chart-%g.png" % y)).read_bytes() == charts.raster.png(svg)


def test_a_failed_png_conversion_is_reported_not_silent(tmp_path, caplog):
    out, cache = tmp_path / "out", tmp_path / "cache"
    out.mkdir()
    cache.mkdir()
    charts = writer([relay("A")], {"A": history([100] * 30)}, cache_dir=str(cache))
    charts.ext, charts.cache = "png", str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: 1 / 0)  # e.g. a broken cairo on the build host
    assert charts.relay(relay("A"), str(out)) == ({}, {})
    assert os.listdir(out) == os.listdir(cache) == [] and "bandwidth-1m.png: division by zero" in caplog.text


def test_each_period_only_shows_its_own_window(tmp_path):
    stale = history([100] * 30, first="2026-06-01 12:00:00")  # 1M stopped updating months ago
    longer = history([100] * 60, key="6_months", first="2026-08-01 12:00:00")
    charts = writer([relay("A")], {"A": {k: dict(stale[k], **longer[k]) for k in stale}})
    assert [list(drawn) for drawn in charts.relay(relay("A"), str(tmp_path))] == [["6m"], []]
    assert os.listdir(tmp_path) == ["bandwidth-6m.svg"]


def test_a_history_that_stopped_leaves_a_gap_up_to_the_window_end(tmp_path):
    # An offline relay: 20 days of history, then nothing until relays_published (Sep 30), and a restart in the gap.
    offline = relay("A", last_restarted="2026-09-25 08:00:00", running=False, last_seen="2026-09-21 11:00:00")
    charts = writer([offline], {"A": history([100] * 20)}, {"A": [999] * 120}, uptime_first="2026-09-01 14:00:00")
    charts.relay(offline, str(tmp_path))
    for name in ("bandwidth-1m.svg", "uptime-1m.svg"):
        lines = texts(tmp_path / name)
        assert "Sep 29" in lines and "Last restarted  Sep 25" in lines
    # Its uptime chart draws the 54 slots of Onionoo's window after its last one at 0%, as Onionoo counts them,
    # and the page's figure for them: 120 of 174 slots up.
    assert "Average 69.0%  ·  Onionoo Running flag" in texts(tmp_path / "uptime-1m.svg")
    # A running relay's history only lags behind Onionoo by a day or two: its axis ends just past it, no gap. One
    # that ended over two slots and a day before relays_published (4 days, not 3) is a stale block: the gap shows,
    # as for a relay no longer running.
    for days, gap in ((27, False), (26, True)):
        charts = writer([relay("A")], {"A": history([100] * days)})
        charts.relay(relay("A"), str(tmp_path))
        write = [p.get("d") for p in ET.parse(tmp_path / "bandwidth-1m.svg").iter("{http://www.w3.org/2000/svg}path")
                 if p.get("stroke") == GREEN]
        last = max(float(x) for d in write for x in re.findall(r"[ML]([\d.]+) ", d))
        assert (last < LEFT + PLOT_WIDTH * 0.95) is gap
    # The bandwidth window and a stopped relay's axis follow the bandwidth document, not the uptime one's publish time.
    offline = relay("A", running=False)
    charts = writer([offline], {"A": history([100] * 20)}, uptime_published="2026-09-26 12:00:00")
    charts.relay(offline, str(tmp_path))
    assert "Sep 29" in texts(tmp_path / "bandwidth-1m.svg")
    # An operator's axis runs on only when every member stopped.
    for running, gap in ((False, True), (None, False)):
        members = [relay("A", running=False), relay("B", running=running)]
        charts = writer(members, {"A": history([100] * 28), "B": history([100] * 28)})
        charts.contact([0, 1], str(tmp_path))
        write = [p.get("d") for p in ET.parse(tmp_path / "bandwidth-1m.svg").iter("{http://www.w3.org/2000/svg}path")
                 if p.get("stroke") == GREEN]
        assert (max(float(x) for d in write for x in re.findall(r"[ML]([\d.]+) ", d)) < LEFT + PLOT_WIDTH * 0.95) is gap


def test_uptime_charts_use_the_uptime_documents_own_window(tmp_path):
    # Uptime from Aug 25: down until Aug 29 12:00, then up. Its document was published Sep 26 (bandwidth: Sep 30),
    # so Onionoo's 1-month window starts Aug 26 12:00: the chart draws its 186 slots, 18 of them down.
    charts = writer([relay("A")], {"A": history([100] * 30)}, {"A": [0] * 24 + [999] * 168},
                    uptime_published="2026-09-26 12:00:00", uptime_first="2026-08-25 14:00:00")
    charts.relay(relay("A"), str(tmp_path))
    assert "Average 90.3%  ·  Onionoo Running flag" in texts(tmp_path / "uptime-1m.svg")
    line = [path.get("d") for path in ET.parse(tmp_path / "uptime-1m.svg").iter("{http://www.w3.org/2000/svg}path")
            if path.get("stroke") == GREEN and path.get("stroke-width") == "2.2"]
    assert len(line) == 1 and len(re.findall(r"[ML]", line[0])) == 186


def test_a_short_uptime_history_is_drawn_without_the_pages_figure(tmp_path):
    # Under 30 slots the page shows no uptime figure, so the chart has no "Average"; one slot is no history.
    for slots, drawn in ((10, True), (1, False)):
        a = relay("A")
        charts = writer([a], {"A": history([100] * 30)}, {"A": [999] * slots}, uptime_first="2026-09-29 14:00:00")
        assert ("1m" in charts.relay(a, str(tmp_path))[1]) is drawn
        if drawn:
            assert not any(text.startswith("Average") for text in texts(tmp_path / "uptime-1m.svg"))


def test_days_under_50_kb_s_leave_the_write_read_strip(tmp_path):
    # Days 10-19 carry 5 KB/s each way: a write/read of 3 there is noise, not out of band.
    write, read = [110] * 30, [100] * 30
    write[10:20], read[10:20] = [15] * 10, [5] * 10
    charts = writer([relay("A"), relay("B")], {"A": history(write, read), "B": history([5] * 30)})
    charts.relay(relay("A"), str(tmp_path))
    lines = texts(tmp_path / "bandwidth-1m.svg")
    assert "Write/read 1.10 overall (typical) · inside p2–p98 throughout" in lines
    strip = [p.get("d") for p in ET.parse(tmp_path / "bandwidth-1m.svg").iter("{http://www.w3.org/2000/svg}path")
             if (p.get("stroke"), p.get("stroke-width")) == (TEXT, "2.2")]
    assert len(strip) == 1 and strip[0].count("M") == 2  # the relay's line breaks over them
    charts.relay(relay("B"), str(tmp_path))
    lines = texts(tmp_path / "bandwidth-1m.svg")
    assert "Under 50 KB/s throughout: too little traffic to compare" in lines
    assert not {"This relay", "Peers (network median)"} & set(lines)  # nothing of its own to set them against


def test_family_and_peer_medians_are_drawn_on_1m_only(tmp_path):
    family = ["A", "B", "C"]
    month, longer = history([100 + i for i in range(30)], [100] * 30), history([100] * 60, key="6_months")
    charts = writer([relay(fp, effective_family=family) for fp in family],
                    {fp: {k: dict(month[k], **longer[k]) for k in month} for fp in family})
    charts.relay(relay("A", effective_family=family), str(tmp_path))
    assert {"Operator Family (median, n=3)", "Peers (network median)"} <= set(texts(tmp_path / "bandwidth-1m.svg"))
    assert not {"Operator Family (median, n=3)", "Peers (network median)"} & set(texts(tmp_path / "bandwidth-6m.svg"))


def test_out_of_band_days_are_red_and_one_alone_gets_a_dot():
    # Guard's p2–p98 is 0.99–1.58: day 10 (1.65) leaves it alone, days 20 and 21 together. Day 26 sits between
    # two days without read, so it has no neighbour to join.
    write, read = [110] * 30, [100] * 30
    write[10] = write[20] = write[21] = 165
    read[25] = read[27] = 0
    drawn = []
    charts = writer([relay("A")], {"A": history(write, read)})
    charts._save = lambda directory, name, draw, *args: drawn.append(draw(*args)) or 0
    charts.relay(relay("A"), None)

    def strip_paths(ops):  # drawn after the strip's clip, so not the legend's swatches
        return [op for op in ops[[op[:2] for op in ops].index(("clip", "r")):] if op[0] == "path"]

    paths = strip_paths(drawn[0].ops)
    line = next(d for _kind, d, color, width, *_rest in paths if (color, width) == (TEXT, 2.2))
    points = re.findall(r"[ML]([\d.]+ [\d.]+)", line)  # days 0-24, 26 (as a dash), 28 and 29
    assert len(points) == 28 and re.search(r"M[\d.]+ [\d.]+h4.4", line)
    # The line's segments at out-of-band days, drawn again in red where they leave the band.
    red = {clip: d for _kind, d, color, _width, _dash, fill, clip in paths if color == RED and fill == "none"}
    assert set(red) == {"ri", "rl"} and all(points[day] in red["ri"] for day in (9, 10, 11, 19, 20, 21, 22))
    # ... clipped to the strip beyond the band: above p98 (1.58) and below p2 (0.99) on its 0.5–1.70 scale.
    clips = {op[1]: op[2:] for op in drawn[0].ops if op[0] == "clip"}
    (left, top, width, height), y = clips["r"], lambda ratio: clips["r"][1] + clips["r"][3] * (1.70 - ratio) / 1.20
    assert clips["ri"] == pytest.approx((left, top, width, y(1.58) - top))
    assert clips["rl"] == pytest.approx((left, y(0.99), width, top + height - y(0.99)))
    # The 1.0 line is the strip's grid line in the axis gray, with no green dashed line.
    assert not [op for op in drawn[0].ops if op[0] == "line" and op[5:8] == (GREEN, 1.0, "7 4")]
    assert not any(points[day] in red["ri"] for day in (5, 15, 25))
    # The legend says what the red means, on charts that draw it only.
    assert "Outside p2–p98" in [op[3] for op in drawn[0].ops if op[0] == "text"]
    # Alone, day 10's red is only a tip: it gets a dot too.
    dots = [d for _kind, d, color, _width, _dash, fill, _clip in paths if fill == RED and d.count("L") == 11]
    assert len(dots) == 1
    xs, ys = zip(*(map(float, point.split()) for point in re.findall(r"[ML]([\d.]+ [\d.]+)", dots[0])))
    assert "%.1f %.1f" % (sum(xs) / 12, sum(ys) / 12) == points[10]
    # Days just past the band edge (0.985 under p2 0.99: 0.6 px) are a sliver of red: each gets a dot.
    write[3:5] = [98.5, 98.5]
    drawn.clear()
    charts = writer([relay("A")], {"A": history(write, read)})
    charts._save = lambda directory, name, draw, *args: drawn.append(draw(*args)) or 0
    charts.relay(relay("A"), None)
    assert len([op for op in strip_paths(drawn[0].ops) if op[5] == RED and op[1].count("L") == 11]) == 3


def test_out_of_band_days_on_either_side_of_the_band_each_get_a_dot():
    # Guard's p2–p98 is 0.99–1.58: day 15 is above it and day 16 below (0.95, 3 px under p2). The line joins them,
    # but each one's red is only a tip on its own side.
    ts = [T0 + timedelta(days=i) for i in range(30)]
    ratios = [1.05] * 15 + [1.65, 0.95] + [1.05] * 13
    svg = bandwidth_chart("1m", (ts, [10 * r for r in ratios], [10.0] * 30, DAY), 100.0, bands_for_role("Guard"), "relay")
    start = [op[:2] for op in svg.ops].index(("clip", "r"))
    assert len([op for op in svg.ops[start:] if op[0] == "path" and op[5] == RED and op[1].count("L") == 11]) == 2
    # The legend explains them, its swatch a red line with a dot; on a chart only below p2 too.
    ratios = [1.05] * 10 + [0.98, 0.97] + [1.05] * 18
    svg = bandwidth_chart("1m", (ts, [10 * r for r in ratios], [10.0] * 30, DAY), 100.0, bands_for_role("Guard"), "relay")
    start = [op[:2] for op in svg.ops].index(("clip", "r"))
    assert "Outside p2–p98" in [op[3] for op in svg.ops if op[0] == "text"]
    assert len([op for op in svg.ops[:start] if op[0] == "path" and op[5] == RED and op[1].count("L") == 11]) == 1
    # Of those two days below p2 (0.99), only the one under 2 px past it is a sliver that gets a dot.
    (_x, top, _w, height), = [op[2:] for op in svg.ops if op[:2] == ("clip", "r")]
    near, far = (height * (0.99 - r) / 1.20 for r in ratios[10:12])
    assert 1 < near < 2 < far < 3
    dots = [op[1] for op in svg.ops[start:] if op[0] == "path" and op[5] == RED and op[1].count("L") == 11]
    ys = [float(y) for y in re.findall(r"[ML][\d.]+ ([\d.]+)", dots[0])] if len(dots) == 1 else []
    assert ys and abs(sum(ys) / len(ys) - (top + height * (1.70 - 0.98) / 1.20)) < 1


def test_a_long_write_read_subtitle_falls_back_to_counts_to_fit():
    # Above and below the Exit+Guard band every third day each, with family and peers out alongside.
    ts = [T0 + timedelta(days=i) for i in range(30)]
    ratios = [(3.0, 0.5, 1.05)[i % 3] for i in range(30)]
    out = dict(zip(ts, ratios))
    svg = bandwidth_chart("1m", (ts, [10 * r for r in ratios], [10.0] * 30, DAY), 100.0, bands_for_role("Exit+Guard"),
                          "relay", overlays={"role": out, "family": out}, family_n=3)
    line = next(op[3] for op in svg.ops if op[0] == "text" and op[3].startswith("Write/read 1"))
    assert line == ("Write/read 1.52 overall (uncommon) · above p98 on 10 of 30 days · below p2 on 10 of 30 days · "
                    "out with the family and other Exit+Guards")
    assert text_width(line, 12) <= PLOT_WIDTH
    # Three runs a side with years do not fit in full, but do as date ranges.
    ts = [T0 + timedelta(days=2 * i) for i in range(30)]
    ratios = [(1.05, 3.0, 3.0, 1.05, 0.5, 0.5)[i % 6] if i < 18 else 1.05 for i in range(30)]
    svg = bandwidth_chart("1y", (ts, [10 * r for r in ratios], [10.0] * 30, 2 * DAY), 100.0, bands_for_role("Guard"),
                          "relay")
    line = next(op[3] for op in svg.ops if op[0] == "text" and op[3].startswith("Write/read 1"))
    assert line.endswith("above p98 Sep 3 '26–Sep 29 '26 (6 of 30 points) · below p2 Sep 9 '26–Oct 5 '26 (6 of 30 points)")


def test_both_panels_break_where_slots_are_missing():
    ts = [T0 + timedelta(days=2 * i) for i in range(6)]  # every other day of a 1-day history
    svg = bandwidth_chart("1m", (ts, [10.0] * 6, [10.0] * 6, DAY), 100.0, bands_for_role("Guard"), "relay")
    lines = [op[1] for op in svg.ops if op[0] == "path" and op[2] in (GREEN, TEXT) and op[5] == "none"]
    assert len(lines) == 2 and all(d.count("M") == 6 for d in lines)


def test_band_names_sit_in_their_own_ranges_beside_plain_grid_labels():
    ts = [T0 + timedelta(days=i) for i in range(5)]

    def labels(role):
        svg = bandwidth_chart("1m", (ts, [10.0] * 5, [10.0] * 5, DAY), 100.0, bands_for_role(role), "relay")
        return {op[3]: op[1:3] for op in svg.ops if op[0] == "text" and op[3] in ("1.0", "p10–p90")}

    # Guard's typical band (1.01–1.17) lies above 1.0: its name goes inside it, clear of the "1.0" grid label.
    guard = labels("Guard")
    assert guard["p10–p90"][0] == guard["1.0"][0] and guard["1.0"][1] - guard["p10–p90"][1] >= 13
    # Exit's (0.96–1.02) and Exit+Guard's (0.97–1.15) are too thin to hold the name clear of it, and hold 1.0: their
    # name goes beside the label.
    for role in ("Exit", "Exit+Guard"):
        exits = labels(role)
        assert abs(exits["p10–p90"][1] - exits["1.0"][1]) < 1 and exits["p10–p90"][0] < exits["1.0"][0] - 20
    # ">p98" goes inside its own range, Guard's 1.58 up to the 1.70 scale top, clear of "1.5".
    svg = bandwidth_chart("1m", (ts, [10.0] * 5, [10.0] * 5, DAY), 100.0, bands_for_role("Guard"), "relay")
    (_x, top, _w, height), = [op[2:] for op in svg.ops if op[:2] == ("clip", "r")]
    spot = next(op[2] for op in svg.ops if op[0] == "text" and op[3] == ">p98") - 12 * 0.35
    assert top <= spot <= top + height * (1.70 - 1.58) / 1.20


def test_overload_legend_and_spike_callout(tmp_path):
    busy = relay("A", last_restarted="2026-09-21 20:00:00", **OVERLOADED)  # restarted after the last point
    charts = writer([busy], {"A": history(SPIKE, [100] * 21)})
    charts.relay(busy, str(tmp_path))
    lines = texts(tmp_path / "bandwidth-1m.svg")
    assert "currently overloaded · last report Sep 29, 22:00 UTC" in lines
    # An offline relay's verdict comes from its last descriptor: not "currently".
    gone = relay("A", running=False, **OVERLOADED)
    writer([gone], {"A": history(SPIKE, [100] * 21)}).relay(gone, str(tmp_path))
    assert "overloaded · last report Sep 29, 22:00 UTC" in texts(tmp_path / "bandwidth-1m.svg")
    assert "Sep 11 · write/read 4.00 · off the 1.70 scale" in lines
    assert "Last restarted  Sep 21" in lines  # inside the axis' right margin, so still marked
    # Off the scale, the lone day is marked by the edge triangle, not a dot.
    assert "<path" in (tmp_path / "bandwidth-1m.svg").read_text() and not [
        line for line in (tmp_path / "bandwidth-1m.svg").read_text().split("<path") if line.count("L") == 11]
    # On the scale: "beyond the Guard p98"; on 1Y, the neighbouring 2-day slots above p98 are named with it.
    charts = writer([relay("A")], {"A": history([100] * 10 + [165] + [100] * 10, [100] * 21)})
    charts.relay(relay("A"), str(tmp_path))
    assert "Sep 11 · write/read 1.65 · beyond the Guard p98" in texts(tmp_path / "bandwidth-1m.svg")
    ts = [T0 + timedelta(days=2 * i) for i in range(10)]
    svg = bandwidth_chart("1y", (ts, [10.0] * 4 + [17.0, 18.0] + [10.0] * 4, [10.0] * 10, 2 * DAY), 100.0,
                          bands_for_role("Guard"), "relay")
    assert "Sep 9 '26–Sep 11 '26 · write/read 1.70 / 1.80 · off the 1.70 scale" in [op[3] for op in svg.ops if op[0] == "text"]
    # A label too long for either side of a peak mid-axis sits over it, inside the plot (clear of the y labels).
    ts = [T0 + timedelta(days=2 * i) for i in range(61)]
    svg = bandwidth_chart("1y", (ts, [10.0] * 29 + [18.1, 19.1, 18.1] + [10.0] * 29, [10.0] * 61, 2 * DAY), 100.0,
                          bands_for_role("Guard"), "relay")
    (x, _y, width, _height), = [op[1:5] for op in svg.ops if op[0] == "rect" and op[5] == CALLOUT_BG]
    assert width > PLOT_WIDTH / 2 and LEFT <= x and x + width <= LEFT + PLOT_WIDTH
    # Wherever the peak is, the box stays inside the plot (not just the canvas).
    ts = [T0 + timedelta(days=i) for i in range(180)]
    for peak in range(180):
        svg = bandwidth_chart("6m", (ts, [10.0] * peak + [16.5] + [10.0] * (179 - peak), [10.0] * 180, DAY), 100.0,
                              bands_for_role("Guard"), "relay")
        (x, _y, width, _height), = [op[1:5] for op in svg.ops if op[0] == "rect" and op[5] == CALLOUT_BG]
        assert LEFT <= x and x + width <= LEFT + PLOT_WIDTH
    # The chart caption comes from compute_relay_stability, not from a hand-picked
    # stamp. A newer zero-hit rate report is on the relay and must not become the caption.
    quiet_at = OVERLOADED["overload_ratelimits"]["timestamp"] + 86400000  # Sep 30, 22:00
    fd_at = quiet_at - 2 * 86400000  # Sep 28, 22:00, still inside 72 hours at the clock below
    evaluated = int(datetime(2026, 9, 30, 23, tzinfo=timezone.utc).timestamp())
    selected = relay("A", running=True, overload_ratelimits={
        "timestamp": quiet_at, "write-count": 0, "read-count": 0},
        overload_fd_exhausted={"timestamp": fd_at})
    selected.update(compute_relay_stability(selected, evaluated))
    assert selected["overload"]["rate"]["state"] == "zero"
    assert selected["overload"]["latest_eligible_ms"] == fd_at
    charts.relay(selected, str(tmp_path))
    assert "currently overloaded · last report Sep 28, 22:00 UTC" in texts(tmp_path / "bandwidth-1m.svg")
    assert "Sep 30, 22:00 UTC" not in texts(tmp_path / "bandwidth-1m.svg")


def test_a_malformed_history_skips_that_chart(tmp_path):
    # Non-numeric slots leave nothing to draw; a malformed interval raises inside the drawing (and, for the
    # 1M history, inside the peer medians too): neither may fail the page, or the build.
    charts = writer([relay("A"), relay("B")], {"A": history(["x", "y", "z"]), "B": history([100] * 30, interval="x")})
    assert charts.relay(relay("A"), str(tmp_path)) == charts.relay(relay("B"), str(tmp_path)) == ({}, {})
    assert os.listdir(tmp_path) == []


def test_operator_chart_sums_members_and_uses_the_role_carrying_most_traffic(tmp_path):
    members = [relay("A", flags=["Exit"]), relay("B", flags=["Exit"]), relay("C"),
               relay("N", contact=""), relay("D", flags=["Exit"]), relay("E")]
    charts = writer(members, {"A": history([100] * 30), "B": history([300] * 30), "C": history([50] * 30),
                              "N": history([50] * 30), "E": history([50] * 30)})
    # Two Guards outnumber the one Exit with history, but the Exit carries three times their traffic.
    assert [list(drawn) for drawn in charts.contact([2, 5, 1, 4], str(tmp_path))] == [["1m"], []]
    lines = texts(tmp_path / "bandwidth-1m.svg")
    assert lines[0] == "example.com  ·  4 relays" and "This operator" in lines
    # D has no history, so its advertised bandwidth stays out of the sum too.
    assert "Advertised  6 Mbit/s" in lines
    assert "Write / read · last 30 days  ·  vs Exit band" in lines and "1,678 Exits · baseline 15 Aug 2026" in lines
    # A tie between roles goes to the first by name, whatever the members' order.
    charts = writer(members, {"A": history([100] * 30), "C": history([100] * 30)})
    for order in ([0, 2], [2, 0]):
        charts.contact(order, str(tmp_path))
        assert "Write / read · last 30 days  ·  vs Exit band" in texts(tmp_path / "bandwidth-1m.svg")
    # Relays without contact info share one hash, but they are not an operator; nor are those whose contact is
    # exactly "none", which the contact page treats alike (" none " is a name there).
    assert charts.contact([3], str(tmp_path)) == ({}, {})
    charts = writer([relay("N", contact="none"), relay("O", contact="none")], {"N": history([50] * 30)})
    assert charts.contact([0, 1], str(tmp_path)) == ({}, {})
    charts = writer([relay("N", contact=" none ")], {"N": history([50] * 30)})
    assert [list(drawn) for drawn in charts.contact([0], str(tmp_path))] == [["1m"], []]


def test_operator_uptime_chart_uses_the_relay_chart_and_the_newest_restart(tmp_path):
    """An operator's uptime charts are the relay uptime chart: same title, axis, legend and average, over the
    mean of the members' series. The restart line is the newest last_restarted of any member, even one with
    no uptime history; an earlier restart is not labelled."""
    members = [relay("A", last_restarted="2026-09-04 08:00:00"),
               relay("B", last_restarted="2026-09-12 08:00:00"),
               relay("C", last_restarted="2026-09-20 08:00:00")]  # no uptime of its own
    charts = writer(members, {fp: history([100] * 30) for fp in "ABC"}, {"A": [999] * 180, "B": [0] * 180})
    bandwidth, uptime = charts.contact([0, 1, 2], str(tmp_path))
    assert list(bandwidth) == ["1m"] and list(uptime) == ["1m"]
    lines = texts(tmp_path / "uptime-1m.svg")
    assert lines[0] == "example.com  ·  3 relays"
    assert "Uptime · last 30 days" in lines and "Uptime (%)" in lines and "Mean running flag" in lines
    assert "Average 50.0%  ·  Onionoo Running flag" in lines
    assert "Last restarted  Sep 20  ·  relayC" in lines and "Last restarted  Sep 12" not in lines
    # A nickname with a newline or past Tor's 19 characters must not break the legend or the SVG.
    messy = relay("A", nickname="line\nbreak " + "W" * 80, last_restarted="2026-09-20 08:00:00")
    odd = relay("B", nickname=["not", "a", "string"], last_restarted="2026-09-01 08:00:00")
    named = writer([messy, odd], {"A": history([100] * 30)}, {"A": [999] * 180})
    named.contact([0, 1], str(tmp_path))
    label = next(line for line in texts(tmp_path / "uptime-1m.svg") if line.startswith("Last restarted"))
    assert label == "Last restarted  Sep 20  ·  line break WWWWWWW…"
    assert "\n" not in label
    assert text_width("Mean running flag", 11.5) + text_width(label, 11.5) < PLOT_WIDTH
    # The non-string nickname is the newest restart, so the legend path evaluates it and keeps the date alone.
    newest_odd = relay("B", nickname=["not", "a", "string"], last_restarted="2026-09-25 08:00:00")
    writer([messy, newest_odd], {"A": history([100] * 30)}, {"A": [999] * 180}).contact([0, 1], str(tmp_path))
    assert "Last restarted  Sep 25" in texts(tmp_path / "uptime-1m.svg")
    # Under 30 slots the relay page shows no figure, so the operator chart doesn't either.
    short = writer([relay("A")], {"A": history([100] * 30)}, {"A": [999] * 10}, uptime_first="2026-09-29 14:00:00")
    assert "1m" in short.contact([0], str(tmp_path))[1]
    assert not any(text.startswith("Average") for text in texts(tmp_path / "uptime-1m.svg"))
    # A restart from before the window is off the axis, as on a relay chart.
    early = writer([relay("A", last_restarted="2026-08-01 08:00:00")], {"A": history([100] * 30)}, {"A": [999] * 180})
    early.contact([0], str(tmp_path))
    assert not any(text.startswith("Last restarted") for text in texts(tmp_path / "uptime-1m.svg"))


def test_a_line_breaks_where_a_slot_is_missing():
    svg = Svg(100)
    ts = [T0 + timedelta(days=day) for day in (0, 1, 3, 4)]  # no Sep 3
    Panel(svg, "p", 0, 0, 100, 100, ts, 0, 10).series([1, 2, 3, 4], GREEN, 2)
    assert svg.ops[-1][1].count("M") == 2
    # With the sampling interval known, a history missing every other slot breaks at each gap too.
    ts = [T0 + timedelta(days=day) for day in (0, 2, 4)]
    Panel(svg, "q", 0, 0, 100, 100, ts, 0, 10, interval=86400).series([1, 2, 3], GREEN, 2)
    assert svg.ops[-1][1].count("M") == 3
    # A point with no neighbour is a short dash; at the axis' start, it starts there instead of half outside the plot.
    assert svg.ops[-1][1].startswith("M0.0 90.0h4")  # not M-2.0


def test_a_lone_slot_without_traffic_sits_on_the_bottom_edge():
    """A lone dash at or just above 0 on an axis from 0 sits on the bottom edge rather than half under the clip; lines
    along the edge, points below the scale and the write/read strip's floor stay where they are."""
    # Sep 11 has no traffic and no neighbour to join: its write and read dashes would lie on the throughput panel's
    # bottom edge, the lower half of their strokes under its clip. They sit on the edge instead.
    ts = [T0 + timedelta(days=day) for day in [*range(9), 10, *range(12, 20)]]
    traffic = [10.0] * 9 + [0.0] + [10.0] * 8
    svg = bandwidth_chart("1m", (ts, traffic, traffic, DAY), 100.0, bands_for_role("Guard"), "relay")
    (_x, top, _w, height), = [op[2:] for op in svg.ops if op[:2] == ("clip", "t")]
    for color, width in ((GREEN, 2.4), (BLUE, 1.7)):
        line, = [op[1] for op in svg.ops if op[0] == "path" and op[2:4] == (color, width)]
        dash, = re.findall(r"M[\d.]+ ([\d.]+)h", line)
        assert float(dash) == pytest.approx(top + height - width / 2, abs=0.06)
    # As does a lone 0% slot on an uptime chart.
    svg = uptime_chart("1m", ts, [100.0] * 9 + [0.0] + [100.0] * 8, DAY, "relay", None, 0.0)
    (_x, top, _w, height), = [op[2:] for op in svg.ops if op[:2] == ("clip", "u")]
    line, = [op[1] for op in svg.ops if op[0] == "path" and op[2:4] == (GREEN, 2.2)]
    assert [float(y) for y in re.findall(r"M[\d.]+ ([\d.]+)h", line)] == [pytest.approx(top + height - 1.1, abs=0.06)]
    # One just above 0 sits on the edge too; a line along it and a point below the scale stay where they are.
    svg = Svg(100)
    ts = [T0 + timedelta(days=day) for day in (0, 1, 3, 5)]
    Panel(svg, "p", 0, 0, 100, 100, ts, 0, 10).series([0, 0, 0.05, -1], GREEN, 2)
    assert re.findall(r"[ML][\d.]+ ([\d.]+)", svg.ops[-1][1]) == ["100.0", "100.0", "99.0", "110.0"]
    # The write/read strip's bottom edge is a cut of its scale, not 0: a day below it is drawn there, under its marker.
    Panel(svg, "s", 0, 0, 100, 100, ts, 0.5, 1.5).series([1.0, None, 0.5, None], TEXT, 2.2)
    assert re.findall(r"[ML][\d.]+ ([\d.]+)", svg.ops[-1][1]) == ["50.0", "100.0"]


def test_text_width_knows_the_charts_punctuation():
    # DejaVu Sans: a subtitle full of "·" and "–" must not look wider than it is, or it collapses needlessly.
    assert text_width("·–…", 100) == pytest.approx(32 + 50 + 100) and text_width("ab", 100) == 61 + 63


def test_svg_text_is_escaped_and_valid_xml():
    svg = Svg(100)
    svg.text(0, 0, "<b>&  x\x01\ud800\ufffe\U0001f600", 10)  # contact strings are operator-controlled
    doc = svg.finish(50).document()
    assert "&lt;b&gt;&amp;&#160;&#160;x\U0001f600<" in doc
    ET.fromstring(doc.encode("utf-8"))


def test_axis_ticks():
    def labels(period, start, end):
        return [label for _t, label in date_ticks(period, [start, end], end)]

    def day(*ymd):
        return datetime(*ymd, tzinfo=timezone.utc)

    assert labels("1m", day(2026, 9, 1), day(2026, 10, 1)) == ["Sep 1", "Sep 8", "Sep 15", "Sep 22", "Sep 29"]
    # Onionoo's daily points sit at noon: no tick at the Tuesday midnight before the first one.
    assert labels("1m", T0, day(2026, 10, 1))[0] == "Sep 8"
    assert labels("6m", day(2025, 11, 5), day(2026, 3, 1))[:3] == ["Dec '25", "Jan '26", "Feb '26"]
    assert labels("5y", day(2022, 3, 1), day(2026, 10, 1)) == ["2023", "2024", "2025", "2026"]
    # Too short to reach two ticks: 1M ticks daily; otherwise the ends are labelled too, with the hour on one day,
    # and the year on month ticks of an axis that runs into the next year.
    assert labels("5y", day(2026, 2, 1), day(2026, 9, 20)) == ["Feb 1 '26", "Sep 20 '26"]
    assert labels("5y", day(2025, 5, 7), day(2026, 9, 20)) == ["May 7 '25", "2026", "Sep 20 '26"]
    assert [label for _t, label in date_ticks("1m", [day(2026, 10, 4, 22), day(2026, 10, 5, 2)], day(2026, 10, 7))] == [
        "Oct 5", "Oct 6", "Oct 7"]
    assert labels("1m", day(2026, 10, 6, 10), day(2026, 10, 6, 14)) == ["Oct 6 10:00", "Oct 6 14:00"]
    assert [label for _t, label in date_ticks("1m", [day(2026, 10, 10, 22), day(2026, 10, 11, 2)], day(2026, 10, 11, 6))
            ] == ["Oct 10 22:00", "Oct 11", "Oct 11 02:00"]  # an end on the midnight tick's day
    assert labels("5y", day(2025, 12, 20), day(2026, 9, 20)) == ["2026", "Sep 20 '26"]  # Dec 20 '25: too near 2026
    assert labels("5y", day(2025, 11, 12), day(2026, 9, 20)) == ["Nov 12 '25", "2026", "Sep 20 '26"]  # 50 of 312 days
    assert [label for _t, label in date_ticks("1y", [day(2025, 9, 1), day(2025, 12, 1)], day(2026, 2, 1))] == [
        "Sep '25", "Nov '25", "Jan '26"]
    assert nice_ticks(126) == [0, 25, 50, 75, 100, 125]
    assert ["%g" % tick for tick in nice_ticks(1.3)] == ["0", "0.25", "0.5", "0.75", "1", "1.25"]


@pytest.mark.parametrize("image_format", ["svg", pytest.param("png", marks=needs_png)])
def test_chart_layout_charts_writes_them_apart_from_the_pages(tmp_path, image_format):
    """--chart-layout charts: a relay's charts go to <out>/charts/relay/<fp>/ and an operator's to
    <out>/charts/contact/<hash>/, the same files (PNGs still linked from the cache, SVG when that is the format),
    with a folder only for those that get a chart."""
    out = tmp_path / "out"
    charts = writer([relay("A"), relay("B")], {"A": history([100] * 30)}, {"A": [999] * 180}, image_format,
                    str(tmp_path / "cache"), root=str(out / CHARTS_DIR))
    page, folder = out / "relay" / "A", out / "charts" / "relay" / "A"
    page.mkdir(parents=True)
    assert charts.folder("relay", "A", str(page)) == str(folder)
    assert [list(drawn) for drawn in charts.relay(relay("A"), charts.folder("relay", "A", str(page)))] == [["1m"], ["1m"]]
    assert os.listdir(page) == []
    assert sorted(os.listdir(folder)) == ["bandwidth-1m." + image_format, "uptime-1m." + image_format]
    if image_format == "png":  # a link to the cached drawing, as beside the pages
        assert os.stat(folder / "bandwidth-1m.png").st_nlink == 2
    assert charts.relay(relay("B"), charts.folder("relay", "B", None)) == ({}, {})
    assert not (out / "charts" / "relay" / "B").exists()
    charts.contact([0, 1], charts.folder("contact", "h" * 32, None))
    assert sorted(os.listdir(out / "charts" / "contact" / ("h" * 32))) == [
        "bandwidth-1m." + image_format, "uptime-1m." + image_format]
    # Beside the pages (the default) a chart's folder is its page's own.
    assert writer([], {}).folder("relay", "A", str(page)) == str(page)


def test_network_bandwidth_chart_matches_the_relay_chart_without_role_bands(tmp_path):
    """The network chart is the relay chart: throughput plus write/read, in Gbit/s, and no role's percentile bands."""
    ts = [T0 + timedelta(days=i) for i in range(4)]
    svg = bandwidth_chart(
        "1m", (ts, [400000, 500000, 600000, 500000], [380000, 480000, 580000, 490000], DAY), 900000, None,
        "Tor network", unit="Gbit/s", subject="Whole network", footnote="Sum of relay write and read")
    path = tmp_path / "bandwidth-1m.svg"
    path.write_text(svg.document(), encoding="utf-8")
    lines = texts(path)
    assert "Tor network" in lines and "Throughput · last 30 days" in lines
    assert "Throughput (Gbit/s)" in lines and "Write / read" in lines
    assert "Write avg 500 Gbit/s (56% of advertised), peak 600 Gbit/s Sep 3" in lines
    assert "Write (outbound)" in lines and "Read (inbound)" in lines and "Advertised  900 Gbit/s" in lines
    assert "Write / read · last 30 days" in lines and "Whole network" in lines
    assert "Write/read 1.04 overall" in lines and "Sum of relay write and read" in lines
    assert not any("Guard" in line or "p98" in line or "This relay" in line or "Typical" in line for line in lines)


def test_network_bandwidth_chart_paints_the_network_census(tmp_path):
    """A network census uses the relay chart's bands, with its own footnote instead of a role baseline."""
    ts = [T0 + timedelta(days=i) for i in range(4)]
    bands = {"role": "network", "n": 9151, "typical_lo": 0.99, "typical_hi": 1.37, "invest_lo": 0.97,
             "invest_hi": 2.01}
    svg = bandwidth_chart(
        "1m", (ts, [400000, 500000, 600000, 500000], [380000, 480000, 580000, 490000], DAY), 900000, bands,
        "Tor network", unit="Gbit/s", subject="Whole network", operator=True,
        footnote="9,151 relays · ≥50 KB/s, ≥3 points")
    path = tmp_path / "bandwidth-1m.svg"
    path.write_text(svg.document(), encoding="utf-8")
    lines = texts(path)
    assert "Write / read · last 30 days  ·  vs network band" in lines
    assert "Whole network" in lines and "Typical  0.99–1.37  ·  p10–p90" in lines
    assert "9,151 relays · ≥50 KB/s, ≥3 points" in lines and "baseline" not in " ".join(lines)
    low = bandwidth_chart(
        "1m", (ts, [500.0] * 4, [1000.0] * 4, DAY), 2000.0,
        {"role": "network", "peers": "relays", "n": 100, "typical_lo": 0.99, "typical_hi": 1.2,
         "invest_lo": 0.9, "invest_hi": 2.0},
        "Tor network", subject="Whole network", operator=True, footnote="100 relays · ≥50 KB/s, ≥3 points")
    assert any("below p2" in line for line in texts_of(low))


def test_network_charts_are_written_for_bandwidth_and_uptime(tmp_path):
    relays = [relay("A"), relay("B")]
    charts = writer(relays, {fp: history([100, 200, 150]) for fp in ("A", "B")},
                    {"A": [999] * 30, "B": [999] * 30})
    bandwidth, uptime = charts.network(str(tmp_path))
    assert bandwidth.keys() == uptime.keys() == {"1m"}
    lines = texts(tmp_path / "bandwidth-1m.svg")
    assert "Gbit/s" in " ".join(lines) and "Write / read · last 30 days  ·  vs network band" in lines
    assert "Whole network" in lines and "9,151 relays · baseline 19 Oct 2026" in lines
    uptime_lines = texts(tmp_path / "uptime-1m.svg")
    assert "Tor network" in uptime_lines and "Relays in that average" in uptime_lines
    assert any("one count per 4-hour slot" in line for line in uptime_lines)


def test_network_uptime_chart_states_the_relay_count_range(tmp_path):
    """The count panel's subtitle is the range of relays in the average, and the slot length."""
    ts = [T0 + timedelta(hours=4 * i) for i in range(4)]
    svg = uptime_chart("1m", ts, [95.0, 94.0, 93.0, 90.0], 14400, "Tor network", None, 93.0, [8795, 9000, 9500, 9839])
    path = tmp_path / "uptime-1m.svg"
    path.write_text(svg.document(), encoding="utf-8")
    lines = texts(path)
    assert "Relays in that average" in lines
    assert "8,795–9,839 relays · one count per 4-hour slot" in lines
    assert "Relays counted" in lines


def test_every_build_starts_the_chart_tree_afresh(tmp_path):
    """clear_chart_tree() drops the charts an earlier --chart-layout charts build wrote, and charts/ with them
    unless it holds something allium did not write. Network charts, beside the health page or under charts/, go too."""
    for kind, name in (("relay", "A" * 40), ("contact", "h" * 32)):
        (tmp_path / "charts" / kind / name).mkdir(parents=True)
        (tmp_path / "charts" / kind / name / "bandwidth-1m.png").write_bytes(b"old")
    (tmp_path / "charts" / "network").mkdir()
    (tmp_path / "charts" / "network" / "uptime-1m.png").write_bytes(b"old")
    (tmp_path / "network").mkdir()
    (tmp_path / "network" / "bandwidth-1m.png").write_bytes(b"old")
    (tmp_path / "charts" / "README.txt").write_text("kept")
    clear_chart_tree(str(tmp_path))
    assert os.listdir(tmp_path / "charts") == ["README.txt"]
    assert not (tmp_path / "network").exists()
    (tmp_path / "charts" / "README.txt").unlink()
    clear_chart_tree(str(tmp_path))
    assert os.listdir(tmp_path) == []
    clear_chart_tree(str(tmp_path))  # nothing to clear


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root removes a read-only folder's files")
def test_a_chart_tree_that_cannot_be_removed_stops_the_build(tmp_path):
    """clear_chart_tree() raises, as the page writer does for relay/ and contact/, instead of leaving an earlier
    build's charts in the output."""
    folder = tmp_path / "charts" / "relay" / ("A" * 40)
    folder.mkdir(parents=True)
    (folder / "bandwidth-1m.png").write_bytes(b"old")
    folder.chmod(0o555)
    try:
        with pytest.raises(PermissionError):
            clear_chart_tree(str(tmp_path))
    finally:
        folder.chmod(0o755)


def test_a_symlinked_chart_tree_stops_the_build_and_is_not_followed(tmp_path):
    """clear_chart_tree() refuses a charts/ that is a symbolic link instead of deleting the linked directory's
    relay/ and contact/, which lie outside the output directory."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "relay" / ("A" * 40)).mkdir(parents=True)
    (elsewhere / "relay" / ("A" * 40) / "bandwidth-1m.png").write_bytes(b"keep")
    out = tmp_path / "out"
    out.mkdir()
    (out / "charts").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(OSError, match="symbolic link"):
        clear_chart_tree(str(out))
    assert (elsewhere / "relay" / ("A" * 40) / "bandwidth-1m.png").read_bytes() == b"keep"


def test_a_symlinked_network_directory_is_not_followed(tmp_path):
    """charts/network as a symbolic link is refused; rmtree must not delete the link's target."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("keep")
    out = tmp_path / "out"
    (out / "charts").mkdir(parents=True)
    (out / "charts" / "network").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(OSError, match="symbolic link"):
        clear_chart_tree(str(out))
    assert (elsewhere / "secret").read_text() == "keep"


def test_a_file_where_the_network_charts_go_is_removed(tmp_path):
    """A file named network blocks the chart directory; the build removes that file and nothing else."""
    (tmp_path / "network").write_text("block")
    (tmp_path / "keep.txt").write_text("keep")
    clear_chart_tree(str(tmp_path))
    assert not (tmp_path / "network").exists()
    assert (tmp_path / "keep.txt").read_text() == "keep"


def test_gbit_spike_callout_sits_on_the_scaled_write_line():
    """A Gbit/s axis must anchor the spike marker on the scaled write, not the raw Mbit/s value."""
    ts = [T0 + timedelta(days=i) for i in range(6)]
    bands = {"role": "network", "peers": "relays", "n": 100, "typical_lo": 0.9, "typical_hi": 1.2,
             "invest_lo": 0.5, "invest_hi": 2.0}
    svg = bandwidth_chart(
        "1m", (ts, [1000, 1000, 1000, 20000, 1000, 1000], [1000] * 6, DAY), 30000, bands, "Tor network",
        unit="Gbit/s", subject="Whole network", operator=True, footnote="100 relays")
    leaders = [op for op in svg.ops if op[0] == "line" and op[5] == MUTED and op[6] == 1]
    assert leaders
    assert 0 < leaders[0][2] < svg.height


def test_chart_writer_png_creates_missing_cache_dir(tmp_path, monkeypatch):
    from allium.lib import workers
    default_root = tmp_path / "missing-cache-root"
    monkeypatch.setattr(workers, "CACHE_DIR", str(default_root))
    fake_raster = SimpleNamespace(VERSION=b"test-v1", lookup=lambda *a, **kw: None, png=lambda *args: b"png")
    monkeypatch.setitem(__import__("sys").modules, "allium.lib.charts.raster", fake_raster)
    charts = writer([], {}, image_format="png")
    assert default_root.is_dir()
    assert charts.trusted_cache_root == os.path.abspath(str(default_root))


def test_chart_writer_sweep_handles_missing_cache_and_skips_directories(tmp_path):
    cache = tmp_path / "cache"
    charts = writer([], {}, cache_dir=str(cache))
    charts.raster = SimpleNamespace(png=lambda *args: b"png")
    charts.sweep()  # missing cache directory must not raise

    cache.mkdir()
    subdir = cache / "nested"
    subdir.mkdir()
    stale = cache / "old.png"
    stale.write_bytes(b"old")
    old_time = charts.started - 120
    os.utime(subdir, (old_time, old_time))
    os.utime(stale, (old_time, old_time))

    charts.sweep()
    assert subdir.is_dir()
    assert not stale.exists()


def test_relay_uptime_chart_returns_none_on_invalid_metadata():
    from allium.lib.charts.series import uptime_section

    r = relay("A" * 40)
    charts = writer([r], {}, uptime={r["fingerprint"]: [999] * 40})
    common = {"identity": r["fingerprint"], "restart": None}
    assert charts._relay_uptime(r, common, "1_month", "1m") is not None

    uptime_section(charts.uptime, r["fingerprint"])["1_month"]["factor"] = -1.0
    assert charts._relay_uptime(r, common, "1_month", "1m") is None
