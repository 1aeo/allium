"""Network pressure charts for the 1M, 6M, 1Y, and 5Y switcher.

The usual range is the frozen May 2025–May 2026 p10–p90 on every period.
The overload chart draws that range as a relay count. Each tick is that count
and the same count as a percent of the median publisher count in the period.
"""

from datetime import datetime, timedelta, timezone
from statistics import median

from ..pressure_history import (
    HIGH_SHARE, guard_below_since, hsdir_noise, series_latest, series_window,
)
from .render import CREDIT, LEFT, PLOT_WIDTH, WIDTH, _header
from .series import PERIOD_SPAN
from .svg import GREEN, GRID, MUTED, ORANGE, RED, Panel, Svg, legend, nice_ticks, text_width

_FOOT = "Usual range is the May 2025–May 2026 p10–p90, frozen."
_COUNT_TICKS = [0, 1500, 3000, 4500, 6000, 7500]


def _finish(svg, panel, foot=None):
    y = panel.top + panel.height + 42
    svg.text(12, y, _FOOT if foot is None else foot, 11, MUTED)
    svg.text(WIDTH - 12, y, CREDIT, 11, MUTED, "end")
    return svg.finish(y + 14)


def _axis_end(stamps):
    span = max((stamps[-1] - stamps[0]).days, 1)
    end = stamps[-1] + timedelta(days=min(36, max(5, int(round(span * 0.1)))))
    cap = datetime(stamps[-1].year, 12, 20, tzinfo=timezone.utc)
    if stamps[-1].month == 12 and stamps[-1].day > 20:
        cap = stamps[-1] + timedelta(days=4)
    return end if end < cap else cap


def _latest(svg, panel, values, text, color):
    indexes = [index for index, value in enumerate(values) if value is not None]
    if not indexes:
        return
    index = indexes[-1]
    x, y = panel.xs[index], panel.y(values[index])
    svg.dot(x, y, 4, color)
    width = text_width(text, 13, bold=True)
    if panel.left + panel.width - x < width + 16:
        svg.text(max(panel.left + 4, x - 14 - width), y - 12, text, 13, color, bold=True)
    else:
        svg.text(x + 10, y + 4, text, 13, color, bold=True)


def _marked(values, pred):
    hit = [value is not None and pred(value) for value in values]
    return [value if any(hit[max(index - 1, 0):index + 2]) else None for index, value in enumerate(values)]


def _clip_band(svg, panel, values, lo, hi, color, clip_id, width=2.4, below=False):
    """Redraw the line inside ``lo``–``hi``. The clip keeps the stroke in that band.

    ``below`` includes ``lo`` and stops short of ``hi`` (counts under the usual range: ``hi`` is p10 and still
    inside). Otherwise the band starts above ``lo`` (p90) and includes the top of the scale.
    """
    top, bottom = panel.y(hi), panel.y(lo)
    if bottom - top <= 1:
        return
    svg.clip(clip_id, panel.left, top, panel.width, bottom - top)
    pred = (lambda value: lo <= value < hi) if below else (lambda value: lo < value <= hi)
    panel.series(_marked(values, pred), color, width, clip=clip_id)


def _enough(values):
    return sum(value is not None for value in values) >= 2


def _shared_end(document):
    """Shared axis end, each series' newest plotted point, and the overload tail."""
    day, latest, partial = series_latest(document)
    if day is None:
        return None, latest, partial
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc), latest, partial


def _through(text, end, day):
    """Name the last day when this series stops before the shared axis."""
    if end is None or day is None or day >= end.date():
        return text
    return "%s · through %s %d" % (text, day.strftime("%b"), day.day)


def _open(document, field, period, flags=False, end=None, partial=None):
    if end is None:
        return None
    stamps, values = series_window(document, field, end, period, flags, partial)
    return (stamps, values) if _enough(values) else None


def _count_status(count, p90, census):
    """``usual``, ``elevated``, or ``high`` from the same count boundaries as the stroke.

    The usual range and the 10% line are shares of the chart's median publishers, drawn as
    relay counts. A day whose own publisher count differs from that median is judged by its
    count, not by its share.
    """
    if count is None or p90 is None or not census:
        return None
    if count <= p90 / 100.0 * census:
        return "usual"
    if p90 < HIGH_SHARE and count <= HIGH_SHARE / 100.0 * census:
        return "elevated"
    return "high"


def _count_marker_color(count, p90, census):
    """Dot color for one day's count. It matches the band the stroke uses."""
    return {"usual": GREEN, "elevated": ORANGE, "high": RED}.get(_count_status(count, p90, census), GREEN)


def _status_since_counts(document, p90, census, partial):
    """``(status, day)`` of the newest count-band run, using the chart's own census."""
    if p90 is None or not census:
        return None, None
    partial = partial or set()
    points = []
    for key in sorted(day_key for day_key in (document.get("days") or {}) if isinstance(day_key, str)):
        try:
            day = datetime.strptime(key, "%Y-%m-%d").date()
        except ValueError:
            continue
        if day in partial:
            continue
        row = document["days"][key] or {}
        share = row.get("overload_share")
        if not isinstance(share, (int, float)):
            continue
        count = _stored_count(row, share)
        if count is None:
            continue
        points.append((day, count))
    if not points:
        return None, None
    current = _count_status(points[-1][1], p90, census)
    began, previous = points[-1][0], points[-1][0]
    for day, count in reversed(points):
        if previous - day > timedelta(days=1) or _count_status(count, p90, census) != current:
            break
        began, previous = day, day
    return current, began


def _band(document, key):
    band = (document.get("bands") or {}).get(key) or {}
    return band.get("p10"), band.get("p90")


def _panel(svg, clip_id, y, stamps, yhi, ticks, ylabel, yfmt, period, height=200):
    panel = Panel(svg, clip_id, LEFT, y, PLOT_WIDTH, height, stamps, 0, yhi, _axis_end(stamps), 86400)
    panel.yaxis(ticks, ylabel, fmt=yfmt, close=True)
    panel.xaxis(period, labels=True)
    return panel


def _scale(values, floor, stay_under, headroom, floor_ticks):
    peak = max(value for value in values if value is not None)
    yhi = floor if peak <= stay_under else max(floor, peak * headroom)
    return yhi, (floor_ticks if yhi <= floor else nice_ticks(yhi))


def _stored_count(row, share):
    """Relays that reported overload, or the share times that day's publishers."""
    count = row.get("overload_overloaded")
    if isinstance(count, (int, float)):
        return count
    publishers = row.get("overload_publishers")
    if isinstance(publishers, (int, float)) and publishers > 0 and isinstance(share, (int, float)):
        return publishers * share / 100.0
    return None


def _publisher_count(row):
    publishers = row.get("overload_publishers")
    return publishers if isinstance(publishers, int) and publishers > 0 else None


def _overload_series(document, stamps, shares):
    """Count and publisher census aligned with the share series. A share gap stays a gap."""
    counts, publishers = [], []
    for stamp, share in zip(stamps, shares):
        if share is None:
            counts.append(None)
            publishers.append(None)
            continue
        row = document["days"].get(stamp.date().isoformat()) or {}
        counts.append(_stored_count(row, share))
        publishers.append(_publisher_count(row))
    return counts, publishers


def _census(publishers, counts):
    """Median publishers on the days this chart actually draws, rounded to a relay."""
    present = [pubs for pubs, count in zip(publishers, counts) if pubs and count is not None]
    if not present:
        return None
    census = int(round(median(present)))
    return census if census > 0 else None


def _percent_ticks(yhi, census):
    """``(count, percent)`` every 5% of ``census`` that still fits on the axis."""
    ticks, percent = [], 0
    while percent <= 100:
        count = census * percent / 100.0
        if count > yhi + 1e-6:
            break
        ticks.append((count, percent))
        percent += 5
    return ticks


def _count_percent_axis(panel, ticks):
    """Tick labels lead with the relay count and follow with its percent of the census."""
    labels = ["{:,.0f} · {:.0f}%".format(count, percent) for count, percent in ticks]
    size = 11 if labels and max(text_width(label, 13) for label in labels) > 108 else 13
    for (count, _percent), label in zip(ticks, labels):
        panel.hline(count, GRID, 1)
        panel.svg.text(panel.left - 8, panel.y(count) + size * 0.35, label, size, MUTED, "end")
    widest = max((text_width(label, size) for label in labels), default=0)
    # Same inset as Panel.yaxis(close=True): the rotated name sits just left of the numbers.
    x = panel.left - 8 - widest - 12
    panel.svg.text(x, panel.top + panel.height / 2, "Relays", size, MUTED, "middle", rotate=True)


def _overload_subtitle(status, began, day, count, share):
    if status and began and day is not None and count is not None and share is not None:
        return "%s since %s %d · %s relays (%.1f%%) on %s %d" % (
            status.capitalize(), began.strftime("%b"), began.day, "{:,}".format(int(round(count))),
            share, day.strftime("%b"), day.day)
    return "Relays that published a descriptor with an overload-general line"


def _reading(count, share):
    return "{:,} · {:.1f}%".format(int(round(count)), share)


def _count_latest(svg, panel, values, text, color):
    """Newest point. The count-and-percent label is wider than a percent, so it sits above the line."""
    indexes = [index for index, value in enumerate(values) if value is not None]
    if not indexes:
        return
    index = indexes[-1]
    x, y = panel.xs[index], panel.y(values[index])
    svg.dot(x, y, 4, color)
    width = text_width(text, 13, bold=True)
    if panel.left + panel.width - x < width + 16:
        label_x = max(panel.left + 4, x - 14 - width)
    else:
        label_x = x + 10
    peak = None
    for point, value in enumerate(values):
        if value is None:
            continue
        px = panel.xs[point]
        if label_x - 6 <= px <= label_x + width + 8:
            py = panel.y(value)
            peak = py if peak is None else min(peak, py)
    baseline = (y - 12) if label_x < x else (y + 4)
    if peak is not None and label_x < x:
        baseline = min(baseline, peak - 18)
    svg.text(label_x, max(panel.top + 16, baseline), text, 13, color, bold=True)


def _count_legend(p10, p90, census):
    """Usual range and the 10% line, in relays, using one census. Returns ``(entries, lo, hi, red_lo)``."""
    lo, hi = p10 / 100.0 * census, p90 / 100.0 * census
    red_at = HIGH_SHARE / 100.0 * census
    entries = [("line", GREEN, None, "Inside usual range (p10–p90)  {:,.0f}–{:,.0f}".format(lo, hi))]
    # Orange is the gap between the usual range and 10%. It is not drawn when p90 is already past 10%,
    # and the red label then names that higher edge so its count is not inside the green band.
    if p90 < HIGH_SHARE:
        entries.append(("line", ORANGE, None, "Up to {:.0f}%  ·  {:,.0f} relays".format(HIGH_SHARE, red_at)))
        entries.append(("line", RED, None, "More than {:.0f}%  ·  {:,.0f}".format(HIGH_SHARE, red_at)))
        red_lo = red_at
    else:
        entries.append(("line", RED, None, "More than {:.1f}%  ·  {:,.0f}".format(p90, hi)))
        red_lo = hi
    return entries, lo, hi, red_lo


def overload_chart(document, period):
    end, latest_points, partial = _shared_end(document)
    opened = _open(document, "overload_share", period, end=end, partial=partial)
    if not opened:
        return None
    stamps, shares = opened
    counts, publishers = _overload_series(document, stamps, shares)
    if not _enough(counts):
        return None
    census = _census(publishers, counts)
    if census is None:
        return None
    p10, p90 = _band(document, "overload")
    status, began = _status_since_counts(document, p90, census, partial)
    latest_day, latest = latest_points["overload_share"]
    latest_count = _stored_count(document["days"].get(latest_day.isoformat()) or {}, latest) if latest_day else None
    svg = Svg(WIDTH)
    y = _header(svg, "", "Relays Reporting Overload · " + PERIOD_SPAN[period],
                _overload_subtitle(status, began, latest_day, latest_count, latest))
    lo = hi = red_lo = None
    if p10 is not None and p90 is not None:
        entries, lo, hi, red_lo = _count_legend(p10, p90, census)
        y += legend(svg, LEFT, y, [entries], min_width=PLOT_WIDTH)
    # Quiet periods stay on a 0–2,000 scale, the same headroom idea as the old 0–30 share scale.
    yhi, _ticks = _scale(counts, 2000, 1800, 1.15, [0, 500, 1000, 1500, 2000])
    panel = Panel(svg, "o" + period, LEFT, y + 6, PLOT_WIDTH, 200, stamps, 0, yhi, _axis_end(stamps), 86400)
    _count_percent_axis(panel, _percent_ticks(yhi, census))
    panel.xaxis(period, labels=True)
    panel.series(counts, GREEN, 2.2)
    if lo is not None:
        panel.hband(lo, hi, GREEN, 0.18)
        if p90 < HIGH_SHARE:
            panel.hband(hi, red_lo, ORANGE, 0.08)
            _clip_band(svg, panel, counts, hi, red_lo, ORANGE, "oe" + period)
        panel.hband(red_lo, yhi, RED, 0.07)
        _clip_band(svg, panel, counts, red_lo, yhi, RED, "oh" + period)
    if latest is not None and latest_count is not None:
        _count_latest(svg, panel, counts, _reading(latest_count, latest),
                      _count_marker_color(latest_count, p90, census))
    foot = ("Tick percents use {:,} publishing relays, the median day in this chart. "
            "Usual range is the May 2025–May 2026 p10–p90, frozen.").format(census)
    return _finish(svg, panel, foot)


def _count_chart(document, period, field, title, subtitle, color, outside, width, opacity, height=200):
    flags = field != "directory"
    end, latest_points, partial = _shared_end(document)
    day, latest = latest_points[field]
    subtitle = _through(subtitle, end, day)
    opened = _open(document, field, period, flags=flags, end=end, partial=partial)
    if not opened:
        return None
    stamps, values = opened
    p10, p90 = _band(document, field)
    if field == "directory":
        yhi, ticks = _scale(values, 80, 70, 1.15, [0, 20, 40, 60, 80])
        ylabel, yfmt, point = "Gbit/s", "{:.0f}", "%.0f"
        usual = "%.1f–%.1f" % (p10, p90) if p10 is not None and p90 is not None else ""
    else:
        yhi, ticks = _scale(values, 7500, 7500, 1.1, _COUNT_TICKS)
        ylabel, yfmt, point = "Relays", "{:,.0f}", "{:,}"
        usual = "%s–%s" % (point.format(p10), point.format(p90)) if p10 is not None and p90 is not None else ""
    svg = Svg(WIDTH)
    y = _header(svg, "", title + " · " + PERIOD_SPAN[period], subtitle)
    if usual and outside:
        inside = "Inside usual range (p10–p90)  " + usual
    else:
        inside = "Daily average"
    entries = [("line", color, None, inside)]
    # The red stroke is drawn only for a threshold the chart actually has. A directory series with no
    # p90, or a flag series missing one edge, must not grow a legend swatch the line never uses.
    outside_drawn = ((outside == "both" and p10 is not None and p90 is not None) or
                     (outside == "above" and p90 is not None))
    if outside_drawn:
        entries.append(("line", RED, None, "Above usual range" if outside == "above" else "Outside usual range"))
    y += legend(svg, LEFT, y, [entries], min_width=PLOT_WIDTH)
    panel = _panel(svg, field[:1] + period, y + 6, stamps, yhi, ticks, ylabel, yfmt, period, height)
    if p10 is not None and p90 is not None:
        panel.hband(p10, p90, GREEN, opacity)
    panel.series(values, color, width)
    if outside == "both" and p10 is not None and p90 is not None:
        _clip_band(svg, panel, values, p90, yhi, RED, "a" + field + period)
        _clip_band(svg, panel, values, 0, p10, RED, "b" + field + period, below=True)
    elif outside == "above" and p90 is not None:
        _clip_band(svg, panel, values, p90, yhi, RED, "a" + field + period, width=2.2)
    if latest is not None:
        # A two-sided flag range needs both edges. Directory only has an upper edge, and the
        # redraw above p90 is already red, so the dot follows that stroke.
        if outside == "above":
            hot = p90 is not None and latest > p90
        elif outside == "both" and p10 is not None and p90 is not None:
            hot = latest < p10 or latest > p90
        else:
            hot = False
        _latest(svg, panel, values, point % latest if field == "directory" else point.format(latest), RED if hot else color)
    return _finish(svg, panel)


def guard_chart(document, period):
    p10, _p90 = _band(document, "guard")
    began, days = guard_below_since(document, p10)
    subtitle = "Daily average count"
    if began:
        subtitle = "Confirms a sustained problem · under the usual range since %s %d · %d days" % (
            began.strftime("%b"), began.day, days)
    return _count_chart(document, period, "guard", "Relays with Guard Flag", subtitle, GREEN, "both", 2.2, 0.14)


def hsdir_chart(document, period):
    off, counted = hsdir_noise(document)
    subtitle = "Daily average count"
    if counted:
        # Median of up to 28 earlier readings. A day with 14 to 27 still counts.
        subtitle = ("May 2025–May 2026 · %d of %d days moved more than 10%% "
                    "from the median of up to 28 earlier readings" % (off, counted))
    return _count_chart(document, period, "hsdir", "Relays with HSDir Flag", subtitle, GREEN, "both", 1.8, 0.12)


def directory_chart(document, period):
    return _count_chart(
        document, period, "directory", "Directory Bytes Served",
        "Bytes relays sent while answering directory requests", GREEN, "above", 2.0, 0.16, height=176)


CHARTS = (
    ("overload", overload_chart),
    ("guard", guard_chart),
    ("hsdir", hsdir_chart),
    ("directory", directory_chart),
)
