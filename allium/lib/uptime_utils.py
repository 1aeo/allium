"""
Uptime calculation utilities for operator reliability analysis.

This module provides shared functions for calculating uptime statistics
to avoid duplication between aroileaders.py and relays.py.
"""

import calendar
import math
import statistics
from datetime import datetime, timezone
from itertools import accumulate
from .error_handlers import handle_calculation_errors
from .statistical_utils import StatisticalUtils
from .time_utils import ONIONOO_HISTORY_PERIODS, parse_onionoo_timestamp


# Onionoo's uptime factor when a block's best interval was 100% running: values
# are normalised to a maximum of 999, and factor = that interval's fraction / 999.
DEFAULT_UPTIME_FACTOR = 1.0 / 999.0

# Onionoo's uptime histories (UptimeDocumentWriter): slot length in seconds and
# the calendar span, in years and months, that each one covers.
ONIONOO_UPTIME_GRAPHS = {
    '1_month': (4 * 3600, 0, 1),
    '6_months': (12 * 3600, 0, 6),
    '1_year': (2 * 86400, 1, 0),
    '5_years': (10 * 86400, 5, 0),
}


def onionoo_uptime_window(published, period):
    """
    Onionoo's current window for an uptime history, in epoch seconds.

    Mirrors Onionoo's GraphHistoryCompiler: the window ends at the latest
    consensus plus one hour, rounded down to a whole slot, and starts one
    calendar period earlier, rounded down the same way. A block's timestamps
    are slot midpoints, so the block of a relay in the latest consensus spans
    exactly this window.

    Args:
        published (datetime): The uptime document's relays_published
        period (str): History key, e.g. '1_month'

    Returns:
        tuple: (start, end, slot_seconds), or None for a missing time or an
        unknown period
    """
    graph = ONIONOO_UPTIME_GRAPHS.get(period)
    if graph is None or published is None:
        return None
    step, years, months = graph
    end = (int(published.timestamp()) + 3600) // step * step
    end_dt = datetime.fromtimestamp(end, timezone.utc)
    # Java's LocalDateTime.minus(Period): move back whole months, clamp the day
    year, month = divmod(end_dt.year * 12 + end_dt.month - 1 - years * 12 - months, 12)
    day = min(end_dt.day, calendar.monthrange(year, month + 1)[1])
    start = int(end_dt.replace(year=year, month=month + 1, day=day).timestamp()) // step * step
    return start, end, step


def _compute_uptime_measurement(uptime_values, factor=None, padded=0, credit=0.0):
    """
    Compute uptime percentage and valid datapoint count in a single pass.
    
    This is the core calculation used by both relay processing and network statistics.
    Returns both values to avoid redundant iteration through the data.
    
    Args:
        uptime_values (list): List of raw uptime values (0-999 scale)
        factor (float, optional): The history block's ``factor``, which turns
            a value into the fraction of the interval the relay was running
            (https://metrics.torproject.org/onionoo.html#uptime). Below
            DEFAULT_UPTIME_FACTOR when the block's best interval was under
            100% running; DEFAULT_UPTIME_FACTOR when missing.
        padded (int): Slots after the block's end that count as 0% (see
            block_window). They lower the average but do not count towards
            the 30-point minimum.
        credit (float): Running time in those padded slots, in slots (the
            relay's last hours before it left the consensus; see block_window).
        
    Returns:
        tuple: (percentage: float, datapoints: int, status: str)
            - percentage: Average uptime as percentage (0.0-100.0), or 0.0 if invalid
            - datapoints: Count of valid raw data points, even when metadata is invalid
            - status: valid, low_uptime, insufficient_data, no_data, or invalid_data
    """
    if not isinstance(uptime_values, (list, tuple)) or not uptime_values:
        return 0.0, 0, 'no_data'
    
    # OPTIMIZATION: Single pass - filter, count, and sum simultaneously
    total = 0
    count = 0
    for v in uptime_values:
        if v is None:
            continue
        if not isinstance(v, bool) and isinstance(v, (int, float)) and 0 <= v <= 999:
            total += v
            count += 1
    
    if factor is None:
        factor = DEFAULT_UPTIME_FACTOR
    if isinstance(factor, bool) or not isinstance(factor, (int, float)):
        return 0.0, count, 'invalid_data'
    try:
        if not math.isfinite(factor) or factor < 0:
            return 0.0, count, 'invalid_data'
    except OverflowError:
        return 0.0, count, 'invalid_data'
    if count == 0:
        return 0.0, count, 'no_data'
    if count < 30:  # Need at least 30 data points (1 month of daily data)
        return 0.0, count, 'insufficient_data'
    # factor * 999.0 is exactly 1.0 for factor 1/999, so those blocks keep
    # their figures bit for bit (UP x% truncates: 57.99999 would show 57%).
    try:
        percentage = (total / (count + padded)) * (100.0 / 999.0) * (factor * 999.0)
        if credit:
            percentage += credit * 100.0 / (count + padded)
    except (TypeError, OverflowError, ZeroDivisionError):
        return 0.0, count, 'invalid_data'
    
    if not math.isfinite(percentage) or percentage < 0 or percentage > 100.0 + 1e-9:
        return 0.0, count, 'invalid_data'
    if percentage <= 1.0:  # Measured low uptime is distinct from invalid metadata.
        return 0.0, count, 'low_uptime'
    
    return min(percentage, 100.0), count, 'valid'


def _compute_uptime_percentage_and_datapoints(uptime_values, factor=None, padded=0, credit=0.0):
    """Backward-compatible (percentage, valid raw datapoints) pair.

    Classification callers use _compute_uptime_measurement's separate status;
    the count must never be repurposed to signal invalid scaling metadata.
    """
    return _compute_uptime_measurement(uptime_values, factor, padded, credit)[:2]


def _network_null_slots(blocks, start, end, step):
    """
    The window slot indices that are null for every relay (see uptime_windows):
    those no block has a value for, up to the last slot any block covers.
    Blocks off the window's slot grid are skipped, as block_window does.
    """
    slots = (end - start) // step
    covers, nulls = [0] * (slots + 1), [0] * slots  # blocks starting/ending at each slot; blocks null there
    for block in blocks:
        if not isinstance(block, dict):
            continue
        first = parse_onionoo_timestamp(block.get('first'))
        values = block.get('values')
        if first is None or not isinstance(values, (list, tuple)) or not values:
            continue
        offset, off_grid = divmod(int(first.timestamp()) - start - step // 2, step)  # window slot of values[0]
        lo, hi = max(offset, 0), min(offset + len(values), slots)
        if off_grid or lo >= hi:
            continue
        covers[lo] += 1
        covers[hi] -= 1
        if None in values:
            for k in range(lo, hi):
                if values[k - offset] is None:
                    nulls[k] += 1
    covering = list(accumulate(covers[:slots]))
    last = max((k for k, n in enumerate(covering) if n), default=-1)
    return frozenset(k for k in range(last + 1) if nulls[k] == covering[k])  # covered by none, or null in all


def uptime_windows(uptime_data):
    """
    Onionoo's current window for each uptime history of an uptime document.

    The windows come from onionoo_uptime_window() and the document's
    relays_published. Onionoo leaves a slot null when it has under 20% of an
    interval's consensuses (an outage), for every relay alike, and trims null
    slots from both ends of a block (GraphHistoryCompiler's firstNonNullIndex
    and lastNonNullIndex), so no block need span the window. Each window's end
    is moved back to the newest block end in the document. A window slot is
    null where no block has a value for it: every block covering it is null
    there (inside a block, Onionoo only leaves an outage null), or no block
    covers it, as with an outage at the window's start, which Onionoo trims
    from every block. None of them counts as downtime. Computed once per
    document and kept on it.

    Args:
        uptime_data (dict): Onionoo uptime document

    Returns:
        dict: {period: (start, end, slot_seconds, null_slots)}, times in epoch
        seconds and null_slots a frozenset of window slot indices; empty without
        relays_published
    """
    if not isinstance(uptime_data, dict) or not uptime_data:
        return {}
    windows = uptime_data.get('_onionoo_uptime_windows')
    if windows is not None:
        return windows
    published = parse_onionoo_timestamp(uptime_data.get('relays_published'))
    relays = uptime_data.get('relays')
    if not isinstance(relays, (list, tuple)):
        relays = ()
    windows = {}
    for period in ONIONOO_UPTIME_GRAPHS:
        window = onionoo_uptime_window(published, period)
        if window is None:
            continue
        start, end, step = window
        blocks = []
        for relay in relays:
            if not isinstance(relay, dict):
                continue
            uptime_section = relay.get('uptime')
            if not isinstance(uptime_section, dict):
                continue
            block = uptime_section.get(period)
            if (isinstance(block, dict)
                    and isinstance(block.get('values'), (list, tuple)) and block['values']
                    and not isinstance(block.get('interval'), bool)
                    and block.get('interval') == step):
                blocks.append(block)
        newest = max((int(last.timestamp()) + step // 2
                      for last in (parse_onionoo_timestamp(block.get('last')) for block in blocks)
                      if last is not None), default=None)
        if newest is not None and start < newest < end and not (newest - start) % step:
            end = newest
        windows[period] = (start, end, step, _network_null_slots(blocks, start, end, step))
    uptime_data['_onionoo_uptime_windows'] = windows
    return windows


def _last_hours_credit(block_end, step, relay, fine, flag):
    """
    Running time, in slots, of a frozen block's first missing slot.

    Onionoo last wrote the document at the relay's last consensus L, so its
    blocks end at the slot boundary at or before L + 1h and the relay's hours
    from there to L + 1h are missing; a rewrite now would count them. The
    1-month block (fine) has them in 4-hour slots for the longer histories; the
    hours after its own end are counted as running: the relay was in the
    consensus at L (with the flag, for a flag history, if it still lists it).
    """
    relay = relay if isinstance(relay, dict) else {}
    last_seen = parse_onionoo_timestamp(relay.get('last_seen'))
    if last_seen is None:
        return 0.0
    until = min(int(last_seen.timestamp()) + 3600, block_end + step)
    if until <= block_end:
        return 0.0
    running, counted_to = 0.0, block_end
    fine = fine if isinstance(fine, dict) else {}
    fine_first = parse_onionoo_timestamp(fine.get('first'))
    fine_values = fine.get('values')
    fine_step = fine.get('interval')
    fine_factor = fine.get('factor')
    fine_factor = DEFAULT_UPTIME_FACTOR if fine_factor is None else fine_factor
    valid_fine_factor = (
        not isinstance(fine_factor, bool)
        and isinstance(fine_factor, (int, float))
    )
    if valid_fine_factor:
        try:
            valid_fine_factor = math.isfinite(fine_factor) and fine_factor >= 0
        except OverflowError:
            valid_fine_factor = False
    if (fine_first is not None and isinstance(fine_values, (list, tuple)) and fine_values
            and not isinstance(fine_step, bool) and isinstance(fine_step, int)
            and 0 < fine_step < step and valid_fine_factor):
        slot0 = int(fine_first.timestamp()) - fine_step // 2  # start of fine_values[0]'s slot
        fine_end = min(slot0 + len(fine_values) * fine_step, until)
        fine_running = 0.0
        fine_valid = True
        for i in range(max(0, -(-(block_end - slot0) // fine_step)), max(0, (fine_end - slot0) // fine_step)):
            v = fine_values[i]
            if not isinstance(v, bool) and isinstance(v, (int, float)) and 0 <= v <= 999:
                try:
                    slot_running = v * fine_factor * fine_step
                except OverflowError:
                    fine_valid = False
                    break
                if not math.isfinite(slot_running) or slot_running > fine_step * (1.0 + 1e-9):
                    fine_valid = False
                    break
                fine_running += slot_running
        if fine_valid:
            running += fine_running
            counted_to = max(block_end, fine_end)
    flags = relay.get('flags')
    if flag is None or (isinstance(flags, (list, tuple, set)) and flag in flags):
        running += max(0, until - counted_to)
    return running / step


def block_window(block, period, windows, relay=None, section=None, flag=None):
    """
    Where an Onionoo history block sits in Onionoo's current window.

    Onionoo counts every hour a relay is missing from the consensus as 0%, but
    it only rewrites a relay's uptime document while the relay appears in new
    consensuses, so an offline relay's blocks stop where it was last seen.
    Slots from before the window drop out, and the window slots after the
    block's last one are the ones Onionoo would add if it rewrote the document
    now: 0%, except for the relay's last hours before it left the consensus.
    The block of a relay in the latest consensus spans the window, less any
    outage slots at its ends: nothing drops out and nothing is missing.

    Args:
        block (dict): Onionoo history block (first, interval, values)
        period (str): History key, e.g. '1_month'
        windows (dict): uptime_windows() of the uptime document
        relay (dict, optional): The relay's details entry (last_seen, flags),
            for the hours between the block's end and its last consensus
        section (dict, optional): The block's section ({period: block}); its
            1-month block gives those hours in 4-hour slots
        flag (str, optional): The flag of a flag history; None for uptime

    Returns:
        tuple: (lo, hi, padding, credit): block['values'][lo:hi] lie inside the
        window; `padding` lists the midpoints (epoch seconds) of the window slots
        missing after the block's end, leaving out the network's null slots, and
        `credit` is their running time in slots. None without a window or the
        block's first slot and interval, or for a block whose slots are not on
        the window's slot grid (not Onionoo data).
    """
    if not isinstance(block, dict):
        return None
    values = block.get('values')
    window = (windows or {}).get(period) if isinstance(values, (list, tuple)) and values else None
    first = parse_onionoo_timestamp(block.get('first')) if window else None
    if first is None or isinstance(block.get('interval'), bool) or block.get('interval') != window[2]:
        return None
    start, end, step, null_slots = window
    offset, off_grid = divmod(int(first.timestamp()) - start - step // 2, step)  # window slot of values[0]
    if off_grid:
        return None
    slots = (end - start) // step
    lo = min(max(-offset, 0), len(values))
    hi = min(max(slots - offset, 0), len(values))
    covered = min(max(offset + len(values), 0), slots)  # window slots up to the block's last one
    padding = [start + step // 2 + k * step for k in range(covered, slots) if k not in null_slots]
    credit = 0.0
    if padding and covered not in null_slots and offset + len(values) > 0:  # the block ends inside the window
        fine = (section or {}).get('1_month') if period != '1_month' else None
        credit = _last_hours_credit(start + covered * step, step, relay, fine, flag)
    return lo, hi, padding, credit


def _block_uptime_measurement(block, period, windows, relay=None, section=None, flag=None):
    """
    Uptime percentage and valid datapoint count of one Onionoo history block,
    over Onionoo's current window (see block_window): what Onionoo would
    publish if it rewrote the relay's document now. Without a window the whole
    block is averaged.

    Args:
        block (dict): Onionoo history block (first, interval, factor, values)
        period (str): History key, e.g. '1_month'
        windows (dict): uptime_windows() of the uptime document
        relay, section, flag: as block_window

    Returns:
        tuple: (percentage, valid raw datapoints, status) as _compute_uptime_measurement
    """
    where = block_window(block, period, windows, relay, section, flag)
    if where is None:
        return _compute_uptime_measurement(block.get('values'), block.get('factor'))
    lo, hi, padding, credit = where
    values = block['values']
    in_window = values if (lo, hi) == (0, len(values)) else values[lo:hi]
    return _compute_uptime_measurement(in_window, block.get('factor'), len(padding), credit)


def _block_uptime_percentage_and_datapoints(block, period, windows, relay=None, section=None, flag=None):
    """Backward-compatible windowed (percentage, valid raw datapoints) pair."""
    return _block_uptime_measurement(block, period, windows, relay, section, flag)[:2]


def index_relays_by_fingerprint(relays):
    """
    Index a list of relay dicts by their 'fingerprint' key.
    
    Shared core for build_uptime_map / build_bandwidth_map and the
    consolidated processors' relay lookups (DRY: one implementation for
    every fingerprint->relay index in the codebase). Entries without a
    fingerprint are skipped; None/empty input yields an empty dict.
    
    Args:
        relays (list or None): List of relay dicts
        
    Returns:
        dict: Mapping of fingerprint -> relay dict
    """
    return {r['fingerprint']: r for r in relays or [] if r.get('fingerprint')}


def build_uptime_map(uptime_data):
    """
    Build fingerprint-to-uptime mapping once for reuse across multiple operators.
    
    PERFORMANCE: This should be called ONCE at the start of batch processing
    (e.g., AROI leaderboard calculation) rather than per-operator to eliminate
    redundant O(n) iterations through uptime_data.
    
    Args:
        uptime_data (dict): Uptime data from Onionoo API
        
    Returns:
        dict: Mapping of fingerprint -> uptime relay data
    """
    return index_relays_by_fingerprint(uptime_data.get('relays') if uptime_data else None)


def extract_relay_uptime_for_period(operator_relays, uptime_data, time_period, uptime_map=None):
    """
    Extract uptime data for all relays in an operator for a specific time period.
    
    This is the core shared logic used by both AROI leaderboards and contact page reliability.
    
    OPTIMIZATION: Accepts pre-built uptime_map for batch processing. When processing
    multiple operators, build the map once with build_uptime_map() and pass it to
    each call to avoid rebuilding the map ~3000+ times.
    
    Args:
        operator_relays (list): List of relay objects for the operator
        uptime_data (dict): Uptime data from Onionoo API
        time_period (str): Time period key (e.g., '6_months', '1_year')
        uptime_map (dict, optional): Pre-built fingerprint->uptime mapping for batch processing
        
    Returns:
        dict: Contains uptime_values (list), relay_breakdown (dict), and valid_relays (int)
    """
    uptime_values = []
    relay_breakdown = {}
    windows = uptime_windows(uptime_data)
    
    # Use pre-built map if provided, otherwise build one (backwards compatibility)
    if uptime_map is None:
        uptime_map = build_uptime_map(uptime_data)
    
    # Process operator relays with O(1) lookups instead of O(m) searches
    for relay in operator_relays:
        fingerprint = relay.get('fingerprint', '')
        nickname = relay.get('nickname', 'Unknown')
        
        if not fingerprint:
            continue
            
        # OPTIMIZATION: O(1) dictionary lookup instead of O(m) linear search
        relay_uptime = uptime_map.get(fingerprint)
        
        if relay_uptime and relay_uptime.get('uptime'):
            period_data = relay_uptime['uptime'].get(time_period, {})
            if period_data.get('values'):
                # Single-pass average + valid-datapoint count
                avg_uptime, data_points, status = _block_uptime_measurement(
                    period_data, time_period, windows, relay, relay_uptime['uptime'])
                # Include relays that HAVE data for the period, even at 0%
                # uptime (excluding them inflated operator averages); skip
                # invalid measurements and insufficient data (<30 points).
                if status != 'invalid_data' and data_points >= 30:
                    uptime_values.append(avg_uptime)
                    relay_breakdown[fingerprint] = {
                        'nickname': nickname,
                        'fingerprint': fingerprint,
                        'uptime': avg_uptime,
                        'data_points': data_points
                    }
    
    return {
        'uptime_values': uptime_values,
        'relay_breakdown': relay_breakdown,
        'valid_relays': len(uptime_values)
    }


@handle_calculation_errors("calculate network uptime percentiles", default_return=None)
def calculate_network_uptime_percentiles(uptime_data, time_period='6_months', relays_by_fingerprint=None):
    """
    Calculate network-wide uptime percentiles for all active relays.
    
    Used to show where an operator fits within the overall network distribution.
    Only excludes relays with ≤1% uptime (essentially offline) and insufficient data points.
    
    Includes all operational relays, including those with poor performance, as they represent 
    the real network experience. Hiding poorly performing relays would misrepresent network reality.
    
    Due to the highly skewed nature of relay uptime data (75% of relays achieve >98% uptime),
    we use median instead of mean to represent "average" network performance, as median
    is robust to outliers and mathematically guaranteed to be valid.
    
    Args:
        uptime_data (dict): Uptime data from Onionoo API containing all network relays
        time_period (str): Time period key (default: '6_months')
        relays_by_fingerprint (dict, optional): Only count these relays, the
            ones the site keeps ({fingerprint: details entry}); the uptime
            document also lists relays the downtime filter drops. Default:
            every relay in the document.
        
    Returns:
        dict: Contains percentile values and statistics for network-wide uptime distribution
    """
    if not uptime_data or not uptime_data.get('relays'):
        return None
    windows = uptime_windows(uptime_data)
        
    network_uptime_values = []
    total_relays_processed = 0
    excluded_relays = {
        'no_uptime_data': 0,
        'insufficient_data': 0, 
        'low_uptime': 0,
        'invalid_data': 0
    }
    
    # Collect uptime data from all active relays in the network
    for relay_uptime in uptime_data.get('relays', []):
        if relays_by_fingerprint is not None and relay_uptime.get('fingerprint') not in relays_by_fingerprint:
            continue
        total_relays_processed += 1
        
        if not relay_uptime.get('uptime'):
            excluded_relays['no_uptime_data'] += 1
            continue
            
        period_data = relay_uptime['uptime'].get(time_period, {})
        if not period_data.get('values'):
            excluded_relays['no_uptime_data'] += 1
            continue
        
        # Calculate average uptime - this includes all relays >1% (includes problem relays)
        # OPTIMIZATION: single pass returns both the average and the valid
        # datapoint count, so exclusion reasons are classified without
        # re-filtering the values list a second time.
        avg_uptime, valid_count, status = _block_uptime_measurement(
            period_data, time_period, windows, (relays_by_fingerprint or {}).get(relay_uptime.get('fingerprint')),
            relay_uptime['uptime'])
        
        if status == 'invalid_data':
            excluded_relays['invalid_data'] += 1
        elif avg_uptime == 0.0:
            # Could be insufficient data, low uptime, or invalid data
            if valid_count == 0:
                excluded_relays['invalid_data'] += 1
            elif valid_count < 30:
                excluded_relays['insufficient_data'] += 1
            else:
                # Must be low uptime (≤1% - essentially offline)
                excluded_relays['low_uptime'] += 1
        else:
            # Valid relay with any operational uptime (> 1%) - includes problem relays
            network_uptime_values.append(avg_uptime)
    
    if len(network_uptime_values) < 10:  # Need sufficient data for meaningful percentiles
        return None
        
    # Sort for percentile calculations
    network_uptime_values.sort()
    
    # Use unified statistical utilities for percentile calculations
    percentiles = StatisticalUtils.calculate_percentiles(network_uptime_values, [5, 25, 50, 75, 90, 95, 99])
    
    # Use median as the "average" - robust to outliers and mathematically guaranteed valid
    # This represents the typical relay performance better than mean in highly skewed distributions
    # and avoids mathematical impossibilities while showing honest network representation
    network_average = percentiles['50th']  # median
    
    # Also calculate arithmetic mean for comparison/debugging
    arithmetic_mean = statistics.mean(network_uptime_values)
    
    result = {
        'percentiles': percentiles,
        'average': network_average,  # This is actually the median for robustness
        'median': percentiles['50th'],
        'arithmetic_mean': arithmetic_mean,  # Included for debugging
        'total_relays': len(network_uptime_values),
        'time_period': time_period,
        'filtering_stats': {
            'total_processed': total_relays_processed,
            'included': len(network_uptime_values),
            'excluded': excluded_relays
        }
    }
    
    return result


# Descending percentile thresholds for operator position lookup:
# (percentile key to compare against, range label, display slot to insert after)
# 'avg' is the display slot name for the 50th percentile / median entry.
_PERCENTILE_POSITIONS = (
    ('99th', '>99th', '99th'),
    ('95th', '95th-99th', '95th'),
    ('90th', '90th-95th', '90th'),
    ('75th', '75th-90th', '75th'),
    ('50th', '50th-75th', 'avg'),
    ('25th', '25th-50th', '25th'),
    ('5th', '5th-25th', '5th'),
)


def find_operator_percentile_position(operator_uptime, network_percentiles):
    """
    Find where an operator's uptime fits within network percentiles.
    
    Args:
        operator_uptime (float): Operator's average uptime percentage
        network_percentiles (dict): Network percentile data from calculate_network_uptime_percentiles
        
    Returns:
        dict: Contains position description and insertion information for display formatting
    """
    if not network_percentiles or not network_percentiles.get('percentiles'):
        return {
            'description': "Unknown",
            'insert_after': None,
            'percentile_range': 'unknown'
        }
        
    percentiles = network_percentiles['percentiles']
    
    # Walk thresholds highest-first; first one the operator meets wins
    for threshold_key, range_label, insert_after in _PERCENTILE_POSITIONS:
        if operator_uptime >= percentiles[threshold_key]:
            return {
                'description': f"{operator_uptime:.1f}% ({range_label} Pct)",
                'insert_after': insert_after,
                'percentile_range': range_label
            }

    # Below 5th percentile - insert at beginning (after label)
    return {
        'description': f"{operator_uptime:.1f}% (<5th Pct)",
        'insert_after': None,
        'percentile_range': '<5th'
    }


def format_network_percentiles_display(network_percentiles, operator_uptime):
    """
    Format the network percentiles display string with operator position and color coding.
    
    Color coding matches operator intelligence section:
    - Above median: Green (#2e7d2e - same as "All" in version compliance)
    - Below median: Dark yellow (#cc9900 - same as "Okay" in diversity ratings)
    - Below 5th percentile: Red (#c82333 - same as "Poor" in diversity ratings)
    
    Args:
        network_percentiles (dict): Network percentile data
        operator_uptime (float): Operator's average uptime percentage
        
    Returns:
        str: Formatted display string with color-coded operator position
    """
    if not network_percentiles or not network_percentiles.get('percentiles'):
        return None
        
    percentiles = network_percentiles['percentiles']
    network_median = network_percentiles.get('average', 0)  # This is actually the median
    
    # Get operator position information
    position_info = find_operator_percentile_position(operator_uptime, network_percentiles)
    insert_after = position_info['insert_after']
    percentile_range = position_info.get('percentile_range', 'unknown')
    
    # Determine operator rating class based on percentile position
    if percentile_range == '<5th':
        # Below 5th percentile: Poor performance
        operator_class = 'al-rating-poor'
    elif operator_uptime >= percentiles.get('50th', 0):
        # Above median: Good performance
        operator_class = 'al-rating-great'
    else:
        # Below median but above 5th percentile: Okay performance
        operator_class = 'al-rating-okay'
    
    # Format operator entry with CSS class
    operator_entry = f'<span class="{operator_class}">Operator: {operator_uptime:.0f}%</span>'
    
    # Build the ordered percentile parts: each display slot is followed by
    # the operator entry when it falls in that slot's range. The median slot
    # ('avg') renders network_median; all others render their percentile.
    display_slots = (
        ('5th', f"5th Pct: {percentiles.get('5th', 0):.0f}%"),
        ('25th', f"25th Pct: {percentiles.get('25th', 0):.0f}%"),
        ('avg', f"50th Pct: {network_median:.0f}%"),
        ('75th', f"75th Pct: {percentiles.get('75th', 0):.0f}%"),
        ('90th', f"90th Pct: {percentiles.get('90th', 0):.0f}%"),
        ('95th', f"95th Pct: {percentiles.get('95th', 0):.0f}%"),
        ('99th', f"99th Pct: {percentiles.get('99th', 0):.0f}%"),
    )
    parts = []
    for slot_key, label in display_slots:
        parts.append(label)
        if insert_after == slot_key:
            parts.append(operator_entry)
    
    # Handle special case for operators below 5th percentile:
    # insert at the beginning (right after the section label)
    if insert_after is None:
        parts.insert(0, operator_entry)
    
    return "<strong>Network Uptime (6mo):</strong> " + ", ".join(parts)


def calculate_statistical_outliers(uptime_values, relay_breakdown, std_dev_threshold=2.0):
    """
    Calculate statistical outliers from uptime values.
    
    Uses unified StatisticalUtils for consistent outlier detection.
    
    Args:
        uptime_values (list): List of uptime percentages
        relay_breakdown (dict): Mapping of fingerprint to relay data
        std_dev_threshold (float): Number of standard deviations for outlier detection
        
    Returns:
        dict: Contains low_outliers and high_outliers lists
    """
    return StatisticalUtils.calculate_outliers(uptime_values, relay_breakdown, std_dev_threshold)


def _calculate_period_statistics(values):
    """
    OPTIMIZATION: Centralized statistical calculation function to eliminate code duplication.
    
    Uses unified StatisticalUtils for consistent statistical calculations.
    
    Args:
        values (list): List of uptime values for statistical analysis
        
    Returns:
        dict: Statistical metrics including mean, median, std_dev, and outlier thresholds
    """
    if len(values) < 3:
        return None
    
    # Use unified statistical utilities
    stats = StatisticalUtils.calculate_basic_statistics(values)
    if not stats:
        return None
    
    # Add two-sigma bounds for outlier detection (maintain backwards compatibility)
    mean = stats['mean']
    std_dev = stats['std_dev']
    
    return {
        'mean': mean,
        'median': stats['median'],
        'std_dev': std_dev,
        'two_sigma_low': max(0.0, mean - 2 * std_dev),  # Lower bound of 0 since negative uptimes impossible
        'two_sigma_high': mean + 2 * std_dev,
        'count': stats['count']
    }


def process_all_uptime_data_consolidated(all_relays, uptime_data, include_flag_analysis=True):
    """
    Consolidated uptime data processing function that extracts all uptime-related data
    in a single pass through the uptime API data to optimize performance.
    
    This replaces multiple separate loops through uptime data with one optimized pass
    that computes:
    - Regular uptime percentages for individual relays
    - Network-wide statistical analysis for outlier detection  
    - Flag-specific uptime data for flag reliability analysis
    
    Args:
        all_relays (list): List of all relay objects
        uptime_data (dict): Onionoo uptime API data
        include_flag_analysis (bool): Whether to include flag reliability analysis
        
    Returns:
        dict: Consolidated uptime analysis with all computed metrics
    """
    if not uptime_data or not all_relays:
        return {
            'relay_uptime_data': {},
            'network_statistics': {},
            'flag_analysis_data': {} if include_flag_analysis else None
        }
    
    # Create fingerprint to relay mapping for fast lookup
    relay_fingerprint_map = index_relays_by_fingerprint(all_relays)
    
    # Initialize data structures for consolidated processing
    relay_uptime_data = {}  # fingerprint -> {uptime_percentages, uptime_datapoints, flag_data}
    network_uptime_values = {p: [] for p in ONIONOO_HISTORY_PERIODS}
    network_flag_data = {}  # flag -> period -> [values] for network statistics
    network_relays_with_uptime = 0  # Track count during processing (avoid re-counting later)
    windows = uptime_windows(uptime_data)
    
    # SINGLE PASS through uptime data - this replaces multiple separate loops
    for uptime_relay in uptime_data.get('relays', []):
        fingerprint = uptime_relay.get('fingerprint')
        if not fingerprint:
            continue
            
        # Check if this relay is in our relay set
        relay_obj = relay_fingerprint_map.get(fingerprint)
        
        # Process regular uptime data
        uptime_percentages = {p: 0.0 for p in ONIONOO_HISTORY_PERIODS}
        uptime_datapoints = {p: 0 for p in ONIONOO_HISTORY_PERIODS}
        invalid_uptime_periods = {}
        uptime_section = uptime_relay.get('uptime', {})
        has_any_uptime = False
        
        for period in ONIONOO_HISTORY_PERIODS:
            period_data = uptime_section.get(period, {})
            if period_data.get('values'):
                # Use optimized single-pass calculation that returns both values
                uptime_percentage, datapoints, status = _block_uptime_measurement(
                    period_data, period, windows, relay_obj, uptime_section)
                uptime_percentages[period] = uptime_percentage
                uptime_datapoints[period] = datapoints
                if status == 'invalid_data':
                    invalid_uptime_periods[period] = status
                
                # Collect for network statistics (only relays with valid uptime
                # that the site keeps: the uptime document also lists relays
                # the downtime filter dropped)
                if uptime_percentage > 0.0 and relay_obj is not None:
                    network_uptime_values[period].append(uptime_percentage)
                    has_any_uptime = True
        
        if has_any_uptime:
            network_relays_with_uptime += 1
        
        # Process flag-specific uptime data (if enabled)
        flag_data = {}
        if include_flag_analysis:
            flags_section = uptime_relay.get('flags', {})
            
            for flag, periods in flags_section.items():
                flag_data[flag] = {}
                
                # Initialize network flag data structure
                if flag not in network_flag_data:
                    network_flag_data[flag] = {p: [] for p in ONIONOO_HISTORY_PERIODS}
                
                for period, data in periods.items():
                    if period in ONIONOO_HISTORY_PERIODS and data.get('values'):
                        # Use optimized single-pass calculation for flag data
                        avg_uptime, datapoints, status = _block_uptime_measurement(
                            data, period, windows, relay_obj, periods, flag)
                        
                        if status != 'invalid_data' and avg_uptime > 0.0:
                            flag_data[flag][period] = {
                                'uptime': avg_uptime,
                                'data_points': datapoints,
                                'relay_info': {
                                    'nickname': relay_obj.get('nickname', 'Unknown') if relay_obj else 'Unknown',
                                    'fingerprint': fingerprint
                                }
                            }
                            
                            # Collect for network flag statistics (kept relays only, as above)
                            if relay_obj is not None:
                                network_flag_data[flag][period].append(avg_uptime)
        
        # Store processed data for this relay (including datapoints for AROI leaderboard display)
        relay_uptime_data[fingerprint] = {
            'uptime_percentages': uptime_percentages,
            'uptime_datapoints': uptime_datapoints,
            'flag_data': flag_data,
            'relay_obj': relay_obj  # Store reference for easy access
        }
        if invalid_uptime_periods:
            relay_uptime_data[fingerprint]['invalid_uptime_periods'] = invalid_uptime_periods
    
    # Calculate network statistics for outlier detection using centralized function
    network_statistics = {}
    for period in ONIONOO_HISTORY_PERIODS:
        values = network_uptime_values[period]
        # OPTIMIZATION: Use centralized statistical calculation function
        network_statistics[period] = _calculate_period_statistics(values)
    
    # Calculate network flag statistics using centralized function (if flag analysis enabled)
    network_flag_statistics = {}
    if include_flag_analysis:
        for flag, periods_data in network_flag_data.items():
            network_flag_statistics[flag] = {}
            for period, values in periods_data.items():
                # OPTIMIZATION: Use centralized statistical calculation function
                network_flag_statistics[flag][period] = _calculate_period_statistics(values)
    
    # Calculate middle-relay (non-Exit, non-Guard) and "other"-relay statistics
    # for the network health dashboard. "Other" covers Directory Authorities,
    # bad relays, and unflagged relays with no significant flags.
    # OPTIMIZATION: classification is period-independent, so classify each
    # relay ONCE and collect values for all periods in a single pass over
    # relay_uptime_data (previously 8 full passes: one per category per period).
    middle_values_by_period = {p: [] for p in ONIONOO_HISTORY_PERIODS}
    other_values_by_period = {p: [] for p in ONIONOO_HISTORY_PERIODS}
    significant_flags = {'Exit', 'Guard', 'Authority', 'BadExit', 'HSDir', 'Fast', 'Stable', 'Running', 'Valid'}

    for relay_data in relay_uptime_data.values():
        relay_obj = relay_data['relay_obj']
        if not relay_obj:  # Only process relays that are in our relay set
            continue
        flags = relay_obj.get('flags', [])
        is_exit = 'Exit' in flags
        is_guard = 'Guard' in flags

        # Middle relays are those that are neither Exit nor Guard (same logic as contact pages)
        is_middle = not is_exit and not is_guard

        # "Other" relays: Directory Authorities (high-priority special relays),
        # bad relays (potentially different uptime patterns), and unflagged
        # relays with no significant flags at all
        if 'Authority' in flags or 'BadExit' in flags:
            is_other = True
        else:
            is_other = is_middle and not significant_flags.intersection(flags)

        if not (is_middle or is_other):
            continue

        uptime_percentages = relay_data['uptime_percentages']
        for period in ONIONOO_HISTORY_PERIODS:
            uptime_value = uptime_percentages.get(period, 0.0)
            if uptime_value > 0:  # Only include relays with actual uptime data
                if is_middle:
                    middle_values_by_period[period].append(uptime_value)
                if is_other:
                    other_values_by_period[period].append(uptime_value)

    # OPTIMIZATION: Use centralized statistical calculation function
    network_middle_statistics = {
        period: _calculate_period_statistics(middle_values_by_period[period])
        for period in ONIONOO_HISTORY_PERIODS
    }
    network_other_statistics = {
        period: _calculate_period_statistics(other_values_by_period[period])
        for period in ONIONOO_HISTORY_PERIODS
    }
    
    return {
        'relay_uptime_data': relay_uptime_data,
        'network_statistics': network_statistics,
        'network_flag_statistics': network_flag_statistics if include_flag_analysis else None,
        'network_middle_statistics': network_middle_statistics,
        'network_other_statistics': network_other_statistics,
        'processing_summary': {
            'total_relays_processed': len(relay_uptime_data),
            # Counted during the main pass (has_any_uptime); avoids another
            # full scan of relay_uptime_data just to recount the same thing
            'network_relays_with_uptime': network_relays_with_uptime,
            'flags_found': list(network_flag_data.keys()) if include_flag_analysis else []
        }
    }
