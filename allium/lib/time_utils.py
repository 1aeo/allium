"""
File: time_utils.py

Time-related utility functions for parsing, formatting, and calculating
timestamps used throughout the allium codebase.
"""

import functools
import math
import time as _time_module

from datetime import datetime, timedelta, timezone

# Time constants (seconds)
SECONDS_PER_MINUTE = 60
SECONDS_PER_HOUR = 3600
SECONDS_PER_DAY = 86400
SECONDS_PER_WEEK = 604800
SECONDS_PER_MONTH = 2592000   # 30 days
SECONDS_PER_YEAR = 31536000   # 365 days

# Shared period name constants (DRY: used across operator_analysis, flag_analysis, network_health)
PERIOD_SHORT_NAMES = {
    '1_month': '1M',
    '3_months': '3M',
    '6_months': '6M',
    '1_year': '1Y',
    '5_years': '5Y',
}

PERIOD_DISPLAY_NAMES = {
    '1_month': '30d',
    '3_months': '90d',
    '6_months': '6mo',
    '1_year': '1y',
    '5_years': '5y',
}

# The four standard Onionoo history periods processed throughout the codebase
# (uptime percentages, bandwidth averages, total-data sums). Single source of
# truth for the canonical short-to-long ordering; reverse it for
# best-available-period (longest-first) lookups.
ONIONOO_HISTORY_PERIODS = ('1_month', '6_months', '1_year', '5_years')


# The same timestamps are parsed over and over (every contact page sort
# variant formats each relay's dates again, ~1.5M parses per run) and
# strptime is slow; parsing is pure and datetimes are immutable.
@functools.lru_cache(maxsize=1 << 16)
def _parse_onionoo_timestamp(timestamp_str):
    try:
        timestamp = datetime.strptime(timestamp_str, '%Y-%m-%d %H:%M:%S')
        return timestamp.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def parse_onionoo_timestamp(timestamp_str):
    """Parse Onionoo timestamp string into datetime object"""
    # Non-strings (None, unhashable lists) never parse: keep them out of the cache
    return _parse_onionoo_timestamp(timestamp_str) if isinstance(timestamp_str, str) else None


def create_time_thresholds():
    """Create common time threshold calculations used across the codebase.
    
    Returns timezone-aware UTC datetimes for safe comparison with
    parse_onionoo_timestamp() results (which are also timezone-aware).
    """
    now = datetime.now(timezone.utc)
    return {
        'now': now,
        'day_ago': now - timedelta(days=1),
        'month_ago': now - timedelta(days=30),
        'six_months_ago': now - timedelta(days=180),
        'year_ago': now - timedelta(days=365)
    }


def format_timestamp_gmt(timestamp=None, fmt="%a, %d %b %Y %H:%M:%S GMT"):
    """Format timestamp as GMT string for HTTP headers and display.

    Args:
        timestamp: Unix timestamp in seconds (defaults to now)
        fmt: strftime format string (default: HTTP-header style)
    """
    if timestamp is None:
        timestamp = _time_module.time()
    return _time_module.strftime(fmt, _time_module.gmtime(timestamp))


def format_collector_time(value):
    """Format a CollecTor document time as 'YYYY-MM-DD HH:MM:SS UTC'.

    Accepts dir-spec timestamps and ISO-8601 file times. Returns '' when the
    document has no time. Does not consult the wall clock.
    """
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("T", " ")
    for suffix in ("+00:00", "Z"):
        if text.endswith(suffix):
            text = text[:-len(suffix)].strip()
    if "." in text:
        text = text.split(".", 1)[0]
    if len(text) < 19 or text[4] != "-" or text[10] != " ":
        return ""
    return text[:19] + " UTC"


def format_collector_span(oldest, latest):
    """Format one document time, or a range when the vote files differ."""
    start = format_collector_time(oldest)
    end = format_collector_time(latest)
    if start and end and start != end:
        return start + " – " + end
    return start or end


def format_time_ago(timestamp_str):
    """Format timestamp as multi-unit time ago (e.g., '2y 3m 2w ago')"""
    try:
        # Use centralized parsing
        timestamp = parse_onionoo_timestamp(timestamp_str)
        if timestamp is None:
            return "unknown"

        now = datetime.now(timezone.utc)

        # Calculate time difference
        diff = now - timestamp
        total_seconds = int(diff.total_seconds())

        if total_seconds < 0:
            return "in the future"

        # Build the result with up to 3 largest units
        parts = []
        units = [
            (SECONDS_PER_YEAR, 'y'),
            (SECONDS_PER_MONTH, 'mo'),
            (SECONDS_PER_WEEK, 'w'),
            (SECONDS_PER_DAY, 'd'),
            (SECONDS_PER_HOUR, 'h'),
            (SECONDS_PER_MINUTE, 'm'),
            (1, 's')
        ]

        # Take the 3 largest non-zero units
        for seconds, unit in units:
            value, total_seconds = divmod(total_seconds, seconds)
            if value > 0:
                parts.append(f"{value}{unit}")
            if len(parts) == 3:
                break

        if not parts:
            return "just now"

        return " ".join(parts) + " ago"

    except (ValueError, TypeError):
        return "unknown"


def format_timestamp(ts_ms):
    """
    Format Onionoo millisecond timestamp to readable 'YYYY-MM-DD HH:MM' string.

    Used as a Jinja2 filter for overload timestamp display.
    Onionoo overload fields (overload_general_timestamp, overload_ratelimits.timestamp,
    overload_fd_exhausted.timestamp) use millisecond Unix timestamps.

    Args:
        ts_ms: Unix timestamp in milliseconds (int), or None/0

    Returns:
        str: Formatted date string, or "N/A" if input is falsy
    """
    if not ts_ms or isinstance(ts_ms, bool) or not isinstance(ts_ms, (int, float)):
        return "N/A"
    try:
        seconds = ts_ms / 1000
        if not math.isfinite(seconds):
            return "N/A"
        dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
        return dt.strftime('%Y-%m-%d %H:%M')
    except (ValueError, TypeError, OSError, OverflowError):
        return "N/A"


def format_timestamp_ago(ts_ms):
    """
    Format Onionoo millisecond timestamp to relative 'X hours/days ago' string.

    Used as a Jinja2 filter for overload timestamp display.

    Args:
        ts_ms: Unix timestamp in milliseconds (int), or None/0

    Returns:
        str: Relative time string like "3 hours ago", or "N/A" if input is falsy
    """
    if not ts_ms or isinstance(ts_ms, bool) or not isinstance(ts_ms, (int, float)):
        return "N/A"
    try:
        seconds = ts_ms / 1000
        if not math.isfinite(seconds):
            return "N/A"
        age_seconds = _time_module.time() - seconds
        if age_seconds < 0:
            return "in the future"
        elif age_seconds < SECONDS_PER_HOUR:
            return f"{int(age_seconds / SECONDS_PER_MINUTE)} minutes ago"
        elif age_seconds < SECONDS_PER_DAY:
            return f"{int(age_seconds / SECONDS_PER_HOUR)} hours ago"
        else:
            return f"{int(age_seconds / SECONDS_PER_DAY)} days ago"
    except (ValueError, TypeError, OverflowError):
        return "N/A"
