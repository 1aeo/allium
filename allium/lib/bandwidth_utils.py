"""
Bandwidth calculation utilities for operator performance analysis.

This module provides shared functions for calculating bandwidth statistics
to enable historic bandwidth leaderboard categories similar to uptime leaderboards.
"""

import math
import statistics
from datetime import datetime, timedelta, timezone

from .statistical_utils import StatisticalUtils
from .time_utils import ONIONOO_HISTORY_PERIODS, parse_onionoo_timestamp
from .uptime_utils import index_relays_by_fingerprint


def _finite_bandwidth(value):
    """Whether a raw or scaled bandwidth sample is a finite, non-negative number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


_finite_history_number = _finite_bandwidth


def _safe_scale(value, factor):
    """Multiply a finite, non-negative sample by factor, or return None when invalid."""
    if not _finite_bandwidth(value) or not _finite_bandwidth(factor):
        return None
    try:
        scaled = value * factor
    except OverflowError:
        return None
    return scaled if _finite_bandwidth(scaled) else None


def calculate_total_data_from_history(history_data):
    """Calculate total bytes transferred from an Onionoo bandwidth history object.
    
    Each period contains compressed data points. Total bytes for a period:
      total = sum(value * factor for each data point) * interval
    where factor converts stored values to bytes/sec and interval is seconds per point.
    
    Args:
        history_data (dict): e.g. {'1_month': {'factor': ..., 'interval': ..., 'values': [...]}, ...}
    
    Returns:
        dict: {'1_month': bytes, '6_months': bytes, '1_year': bytes, '5_years': bytes}
    """
    if not isinstance(history_data, dict):
        return {period: 0 for period in ONIONOO_HISTORY_PERIODS}
    result = {}
    for period in ONIONOO_HISTORY_PERIODS:
        pd = history_data.get(period)
        if not isinstance(pd, dict):
            result[period] = 0
            continue
        factor = pd.get('factor', 0)
        interval = pd.get('interval', 0)
        values = pd.get('values', [])
        if (isinstance(values, (list, tuple)) and values
                and _finite_bandwidth(factor) and factor > 0
                and _finite_bandwidth(interval) and interval > 0):
            scaled_values = [s for v in values if (s := _safe_scale(v, factor)) is not None]
            if scaled_values:
                try:
                    total = sum(scaled_values) * interval
                except OverflowError:
                    total = None
                result[period] = total if _finite_bandwidth(total) else 0
            else:
                result[period] = 0
        else:
            result[period] = 0
    return result


def calculate_relay_bandwidth_average(bandwidth_values):
    """Calculate average bandwidth from a list of bandwidth values."""
    if not isinstance(bandwidth_values, (list, tuple)) or not bandwidth_values:
        return 0.0
    
    total = count = 0
    for v in bandwidth_values:
        if _finite_bandwidth(v):
            try:
                total += v
            except OverflowError:
                return 0.0
            if not _finite_bandwidth(total):
                return 0.0
            count += 1
    
    return total / count if count >= 30 else 0.0  # Need at least 30 data points

def build_bandwidth_map(bandwidth_data):
    """
    Build fingerprint-to-bandwidth mapping once for reuse across multiple operators.
    
    PERFORMANCE: This should be called ONCE at the start of batch processing
    (e.g., AROI leaderboard calculation) rather than per-operator to eliminate
    redundant O(n) iterations through bandwidth_data (~10k+ relays).
    
    Args:
        bandwidth_data (dict): Bandwidth data from Onionoo API
        
    Returns:
        dict: Mapping of fingerprint -> bandwidth relay data
    """
    return index_relays_by_fingerprint(bandwidth_data.get('relays') if bandwidth_data else None)

def _get_stability_category(cv, network_cv_stats):
    """Determine stability category from CV value and network thresholds."""
    if network_cv_stats and all(k in network_cv_stats for k in ['p25', 'p50', 'p90']):
        if cv < network_cv_stats['p25']: return "Great", "great"
        elif cv < network_cv_stats['p50']: return "Good", "good"
        elif cv < network_cv_stats['p90']: return "Variable", "variable"
        else: return "Extreme", "extreme"
    else:
        # Static fallback thresholds
        if cv < 25: return "Great", "great"
        elif cv < 50: return "Good", "good"
        elif cv < 100: return "Variable", "variable"
        else: return "Extreme", "extreme"

def _calculate_bandwidth_stability(mean_bandwidth, std_dev, network_cv_stats, bandwidth_formatter):
    """Calculate bandwidth stability (coefficient of variation) metrics."""
    if not _finite_bandwidth(mean_bandwidth) or mean_bandwidth <= 0 or not _finite_bandwidth(std_dev):
        return None
        
    try:
        cv = (std_dev / mean_bandwidth) * 100
    except OverflowError:
        return None
    if not math.isfinite(cv):
        return None
    category, color = _get_stability_category(cv, network_cv_stats)
    
    # Format units
    std_dev_formatted = std_dev
    mean_formatted = mean_bandwidth
    std_dev_unit = mean_unit = "bytes/s"
    
    if bandwidth_formatter:
        std_dev_unit = bandwidth_formatter.determine_unit(std_dev)
        mean_unit = bandwidth_formatter.determine_unit(mean_bandwidth)
        std_dev_formatted = bandwidth_formatter.format_bandwidth_with_unit(std_dev, std_dev_unit)
        mean_formatted = bandwidth_formatter.format_bandwidth_with_unit(mean_bandwidth, mean_unit)
    
    return {
        'coefficient_of_variation': cv,
        'category': category,
        'color': color,
        'std_dev_formatted': std_dev_formatted,
        'std_dev_unit': std_dev_unit,
        'mean_formatted': mean_formatted,
        'mean_unit': mean_unit
    }

def _calculate_peak_performance(operator_relays, bandwidth_map, period, mean_bandwidth):
    """Calculate peak performance and capacity utilization metrics."""
    if not _finite_bandwidth(mean_bandwidth) or mean_bandwidth <= 0:
        return None, None
    historical_max_values = []
    historical_max_by_period = {}
    
    for relay in operator_relays:
        if not isinstance(relay, dict):
            continue
        fingerprint = relay.get('fingerprint', '')
        if not fingerprint:
            continue
            
        relay_bandwidth = bandwidth_map.get(fingerprint)
        read_history = relay_bandwidth.get('read_history') if isinstance(relay_bandwidth, dict) else None
        if not isinstance(read_history, dict):
            continue
            
        # Historical values for peak detection
        for hist_period in ['1_year', '5_years']:
            hist_data = read_history.get(hist_period)
            if not isinstance(hist_data, dict):
                continue
            hist_values_raw = hist_data.get('values')
            hist_factor = hist_data.get('factor')
            if (isinstance(hist_values_raw, (list, tuple)) and hist_values_raw
                    and _finite_bandwidth(hist_factor) and hist_factor > 0):
                hist_values = [scaled for v in hist_values_raw
                               if (scaled := _safe_scale(v, hist_factor)) is not None]
                if hist_values:
                    period_max = max(hist_values)
                    if hist_period not in historical_max_by_period or period_max > historical_max_by_period[hist_period]:
                        historical_max_by_period[hist_period] = period_max
                    historical_max_values.extend(hist_values)
    
    if not historical_max_values or mean_bandwidth <= 0:
        return None, None
    
    historical_max = max(historical_max_values)
    if historical_max <= 0:
        return None, None

    # Determine peak source for dynamic display
    peak_source_period = None
    for period_name, period_max in historical_max_by_period.items():
        if period_max == historical_max:
            peak_source_period = period_name
            break
    
    period_display = {
        '5_years': 'all-time 5yr peak',
        '1_year': 'all-time 1yr peak'
    }.get(peak_source_period, 'historical peak')
    
    ratio = mean_bandwidth / historical_max
    utilization = ratio * 100
    if not math.isfinite(ratio) or not math.isfinite(utilization):
        return None, None
    
    peak_performance = {
        'ratio': ratio,
        'percentage': utilization,
        'historical_peak': historical_max,
        'time_periods': '1Y/5Y data',
        'display': f"{utilization:.0f}% of historical peak (1Y/5Y data)"
    }
    
    capacity_utilization = {
        'utilization_percentage': utilization,
        'historical_maximum': historical_max,
        'peak_source_period': peak_source_period,
        'time_periods': f'current 6mo avg vs {period_display}',
        'display': f"{utilization:.0f}% of all-time peak capacity (current 6mo avg vs {period_display})"
    }
    
    return peak_performance, capacity_utilization

def _calculate_growth_trend(operator_relays, bandwidth_map, period):
    """Calculate simplified growth trend metrics."""
    if period != '6_months':
        return None

    # Reuse the timestamp-aligned observations used by operator averages.
    stamps, daily_totals = _operator_bandwidth_series(
        operator_relays, None, period, bandwidth_map)

    if len(daily_totals) < 60:  # Need at least ~2 months
        return None
    
    # Compare first vs last third
    third = len(daily_totals) // 3
    older_avg = statistics.mean(daily_totals[:third])
    recent_avg = statistics.mean(daily_totals[-third:])
    
    if older_avg <= 0:
        return None
    
    growth_rate = ((recent_avg - older_avg) / older_avg) * 100
    if not math.isfinite(growth_rate):
        return None
    
    # Simplified trend description
    if growth_rate > 5:
        trend_desc = "Growth"
    elif growth_rate < -5:
        trend_desc = "Decline" 
    else:
        trend_desc = "Stable"
    
    # These are thirds of observed slots, as before. Missing dates are not
    # zero traffic, and labels must describe the actual observations compared.
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    recent_start, data_end = (epoch + timedelta(seconds=stamp) for stamp in (stamps[-third], stamps[-1]))
    older_start, older_end = (epoch + timedelta(seconds=stamp) for stamp in (stamps[0], stamps[third - 1]))
    recent_display = f"most recent ({recent_start.strftime('%b %d')} - {data_end.strftime('%b %d, %Y')})"
    older_display = f"least recent ({older_start.strftime('%b %d')} - {older_end.strftime('%b %d, %Y')})"
    display = f"{trend_desc} ({growth_rate:+.1f}%) for {recent_display} vs {older_display}"
    
    return {
        'growth_rate': growth_rate,
        'trend_description': trend_desc,
        'display': display
    }

def calculate_bandwidth_reliability_metrics(
    operator_relays, bandwidth_data, period, mean_bandwidth, std_dev,
    network_cv_stats=None, bandwidth_formatter=None, bandwidth_map=None
):
    """Calculate comprehensive bandwidth reliability metrics for an operator.

    OPTIMIZATION: Accepts a pre-built bandwidth_map for batch processing so
    per-contact callers don't rebuild the ~10k-entry map on every call.
    """
    metrics = {
        'bandwidth_stability': None,
        'peak_performance': None,
        'growth_trend': None,
        'capacity_utilization': None
    }
    
    if (not operator_relays or (not bandwidth_data and bandwidth_map is None)
            or not _finite_bandwidth(mean_bandwidth) or mean_bandwidth <= 0):
        return metrics
    
    # Use pre-built map if provided, otherwise build one (backwards compatibility)
    if bandwidth_map is None:
        bandwidth_map = build_bandwidth_map(bandwidth_data)
    
    # Calculate individual metrics
    metrics['bandwidth_stability'] = _calculate_bandwidth_stability(
        mean_bandwidth, std_dev, network_cv_stats, bandwidth_formatter)
    
    peak_perf, capacity_util = _calculate_peak_performance(
        operator_relays, bandwidth_map, period, mean_bandwidth)
    metrics['peak_performance'] = peak_perf
    metrics['capacity_utilization'] = capacity_util
    
    metrics['growth_trend'] = _calculate_growth_trend(
        operator_relays, bandwidth_map, period)
    
    return metrics

# Onionoo BandwidthDocumentWriter's native bucket sizes in seconds.
# Unlike uptime, bandwidth uses daily 1M/6M, two-day 1Y, and ten-day 5Y slots.
_BANDWIDTH_INTERVALS = {'1_month': 86400, '6_months': 86400, '1_year': 172800, '5_years': 864000}


def _scaled_history_value(value, factor):
    """A valid normalized observation in original bytes/s, or None for a gap."""
    if not _finite_history_number(value) or value > 999:
        return None
    return _safe_scale(value, factor)


def _operator_bandwidth_series(operator_relays, bandwidth_data, period, bandwidth_map=None):
    """Observed read-bandwidth sums at matching UTC bucket midpoints.

    A null or absent sample contributes nothing, but a time with no observations
    is omitted rather than invented as zero. Incompatible resolutions/off-grid
    blocks are skipped, never interpolated. Preserve member addition order.
    The extent is the union of supplied observations, not a new window anchored
    to document publication: Onionoo's history keys refer to each relay's last
    known history. Work is bounded by the supplied arrays, never the date span.
    Source: https://metrics.torproject.org/onionoo.html#history and
    Onionoo writer/{BandwidthDocumentWriter,GraphHistoryCompiler}.java.
    """
    if not operator_relays or period not in _BANDWIDTH_INTERVALS:
        return [], []
    if bandwidth_map is None:
        bandwidth_map = build_bandwidth_map(bandwidth_data)
    interval = _BANDWIDTH_INTERVALS[period]
    totals = {}
    for relay in operator_relays:
        if not isinstance(relay, dict):
            continue
        fp = relay.get('fingerprint')
        if not isinstance(fp, str) or not fp:
            continue
        row = bandwidth_map.get(fp)
        history = row.get('read_history') if isinstance(row, dict) else None
        block = history.get(period) if isinstance(history, dict) else None
        if (not isinstance(block, dict)
                or isinstance(block.get('interval'), bool)
                or block.get('interval') != interval):
            continue
        first, last = (parse_onionoo_timestamp(block.get(key)) for key in ('first', 'last'))
        values, factor = block.get('values'), block.get('factor')
        if (first is None or last is None or not isinstance(values, (list, tuple))
                or not values or not factor or not _finite_history_number(factor)):
            continue
        first, last = int(first.timestamp()), int(last.timestamp())
        if (first - interval // 2) % interval or last != first + (len(values) - 1) * interval:
            continue
        for index, value in enumerate(values):
            scaled = _scaled_history_value(value, factor)
            if scaled is None:
                continue
            stamp = first + index * interval
            total = totals.get(stamp, 0) + scaled
            if not _finite_history_number(total):
                return [], []  # an overflowing sum is not a usable operator statistic
            totals[stamp] = total
    stamps = sorted(totals)
    return stamps, [totals[stamp] for stamp in stamps]


def extract_operator_daily_bandwidth_totals(operator_relays, bandwidth_data, time_period, bandwidth_map=None):
    """Sum matching observed read-bandwidth buckets, then average their totals.

    ``bandwidth_data`` builds a lookup only when no prebuilt map is supplied;
    its publication time does not trim provided history. The legacy names count
    observed buckets (daily for 1M/6M, two-day for 1Y, ten-day for 5Y). No missing
    sample is treated as measured zero, and missing metadata is not aligned by
    array index. All three public result fields retain their existing types.
    """
    _stamps, daily_totals = _operator_bandwidth_series(operator_relays, bandwidth_data, time_period, bandwidth_map)
    return {
        'daily_totals': daily_totals,
        'average_daily_total': statistics.mean(daily_totals) if daily_totals else 0.0,
        'valid_days': len(daily_totals)
    }

def extract_relay_bandwidth_for_period(operator_relays, bandwidth_data, time_period, bandwidth_map=None):
    """
    Extract bandwidth data for all relays in an operator for a specific time period.
    
    OPTIMIZATION: Accepts pre-built bandwidth_map for batch processing. When processing
    multiple operators, build the map once with build_bandwidth_map() and pass it to
    each call to avoid rebuilding the map ~3000+ times.
    
    Args:
        operator_relays (list): List of relay objects for the operator
        bandwidth_data (dict): Bandwidth data from Onionoo API (used only if bandwidth_map is None)
        time_period (str): Time period key (e.g., '6_months', '1_year')
        bandwidth_map (dict, optional): Pre-built fingerprint->bandwidth mapping for batch processing
        
    Returns:
        dict: Contains bandwidth_values, relay_breakdown, and valid_relays
    """
    bandwidth_values = []
    relay_breakdown = {}
    
    # Use pre-built map if provided, otherwise build one (backwards compatibility)
    if bandwidth_map is None:
        bandwidth_map = build_bandwidth_map(bandwidth_data) if bandwidth_data else {}
    
    for relay in operator_relays:
        if not isinstance(relay, dict):
            continue
        fingerprint = relay.get('fingerprint', '')
        nickname = relay.get('nickname', 'Unknown')
        
        if not isinstance(fingerprint, str) or not fingerprint:
            continue
            
        relay_bandwidth = bandwidth_map.get(fingerprint)
        read_history = relay_bandwidth.get('read_history') if isinstance(relay_bandwidth, dict) else None
        if isinstance(read_history, dict):
            period_data = read_history.get(time_period)
            if isinstance(period_data, dict):
                values = period_data.get('values')
                factor = period_data.get('factor')
                if isinstance(values, (list, tuple)) and values and _finite_bandwidth(factor) and factor > 0:
                    actual_values = [s for v in values if (s := _safe_scale(v, factor)) is not None]

                    avg_bandwidth = calculate_relay_bandwidth_average(actual_values)
                    if avg_bandwidth > 0:
                        bandwidth_values.append(avg_bandwidth)
                        relay_breakdown[fingerprint] = {
                            'nickname': nickname,
                            'fingerprint': fingerprint,
                            'bandwidth': avg_bandwidth,
                            'data_points': len(actual_values)
                        }
    
    return {
        'bandwidth_values': bandwidth_values,
        'relay_breakdown': relay_breakdown,
        'valid_relays': len(bandwidth_values)
    }

def process_all_bandwidth_data_consolidated(all_relays, bandwidth_data, include_flag_analysis=True):
    """Consolidated bandwidth data processing function."""
    if not isinstance(bandwidth_data, dict) or not bandwidth_data or not all_relays:
        return {'relay_bandwidth_data': {}, 'network_flag_statistics': {} if include_flag_analysis else None}
    
    # Create fingerprint mapping
    relay_fingerprint_map = index_relays_by_fingerprint(all_relays)
    
    # Initialize data structures
    relay_bandwidth_data = {}
    network_flag_data = {}
    
    # Process bandwidth data
    relays_list = bandwidth_data.get('relays')
    for bandwidth_relay in (relays_list if isinstance(relays_list, list) else ()):
        if not isinstance(bandwidth_relay, dict):
            continue
        fingerprint = bandwidth_relay.get('fingerprint')
        if not isinstance(fingerprint, str) or not fingerprint:
            continue
            
        relay_obj = relay_fingerprint_map.get(fingerprint)
        bandwidth_averages = {'6_months': 0.0, '1_year': 0.0, '5_years': 0.0}
        raw_read_history = bandwidth_relay.get('read_history')
        read_history = raw_read_history if isinstance(raw_read_history, dict) else {}
        
        for period in ['6_months', '1_year', '5_years']:
            period_data = read_history.get(period)
            if isinstance(period_data, dict):
                values = period_data.get('values')
                factor = period_data.get('factor')
                if isinstance(values, (list, tuple)) and values and _finite_bandwidth(factor) and factor > 0:
                    actual_values = [s for v in values if (s := _safe_scale(v, factor)) is not None]
                    bandwidth_averages[period] = calculate_relay_bandwidth_average(actual_values)
        
        # Flag analysis
        flag_data = {}
        flags = relay_obj.get('flags') if isinstance(relay_obj, dict) else None
        if include_flag_analysis and isinstance(flags, (list, tuple, set)):
            for flag in ['Fast', 'Stable', 'Guard', 'Exit', 'HSDir', 'V2Dir', 'Authority', 'Running']:
                if flag in flags:
                    if flag not in network_flag_data:
                        network_flag_data[flag] = {}
                    
                    for period in ['6_months', '1_year', '5_years']:
                        if bandwidth_averages[period] > 0:
                            if period not in network_flag_data[flag]:
                                network_flag_data[flag][period] = []
                            network_flag_data[flag][period].append(bandwidth_averages[period])
                    
                    flag_data[flag] = bandwidth_averages
        
        # Calculate total data transferred (read + write) per period
        write_total = calculate_total_data_from_history(bandwidth_relay.get('write_history'))
        read_total = calculate_total_data_from_history(read_history)
        total_data = {p: write_total.get(p, 0) + read_total.get(p, 0)
                      for p in ONIONOO_HISTORY_PERIODS}
        
        fields = overload_fields(bandwidth_relay)
        relay_bandwidth_data[fingerprint] = {
            'bandwidth_averages': bandwidth_averages,
            'total_data': total_data,
            'flag_data': flag_data,
            # Presence is recorded separately from the value so an explicit
            # null or empty object is not treated as a missing field.
            'overload_ratelimits': fields['ratelimits'],
            'overload_ratelimits_present': fields['ratelimits_present'],
            'overload_fd_exhausted': fields['fd'],
            'overload_fd_exhausted_present': fields['fd_present'],
        }
    
    # Calculate network flag statistics
    network_flag_statistics = {}
    if include_flag_analysis:
        for flag, periods in network_flag_data.items():
            network_flag_statistics[flag] = {}
            for period, values in periods.items():
                if values and len(values) >= 3:
                    # Use unified statistical utilities (same statistics.mean/
                    # stdev as before, so values are byte-identical)
                    stats = StatisticalUtils.calculate_basic_statistics(values)
                    if stats is None:
                        continue
                    mean_bw = stats['mean']
                    std_dev = stats['std_dev']

                    network_flag_statistics[flag][period] = {
                        'mean': mean_bw,
                        'std_dev': std_dev,
                        'two_sigma_low': max(0.0, mean_bw - 2 * std_dev),
                        'two_sigma_high': mean_bw + 2 * std_dev,
                        'count': stats['count']
                    }
    
    return {
        'relay_bandwidth_data': relay_bandwidth_data,
        'network_flag_statistics': network_flag_statistics if include_flag_analysis else None,
        'processing_summary': {
            'total_relays_processed': len(relay_bandwidth_data),
            'network_relays_with_bandwidth': len([r for r in relay_bandwidth_data.values() if any(p > 0 for p in r['bandwidth_averages'].values())]),
            'flags_found': list(network_flag_data.keys()) if include_flag_analysis else []
        }
    }


def overload_fields(row):
    """Presence and value of the two /bandwidth overload objects on one row."""
    def field(key):
        present = isinstance(row, dict) and key in row
        return present, (row[key] if present else None)
    rate_present, rate = field('overload_ratelimits')
    fd_present, fd = field('overload_fd_exhausted')
    return {
        'ratelimits_present': rate_present,
        'ratelimits': rate,
        'fd_present': fd_present,
        'fd': fd,
    }


def bandwidth_overload_index(bandwidth_data):
    """Map fingerprint to overload-field presence for a loaded bandwidth document.

    Returns None when the payload is not a loaded Onionoo bandwidth document
    (endpoint disabled, fetch failed, or the body has no relays list). An empty
    relays list is a loaded document in which every fingerprint is absent.
    """
    if not isinstance(bandwidth_data, dict) or not isinstance(bandwidth_data.get('relays'), list):
        return None
    index = {}
    for row in bandwidth_data['relays']:
        if not isinstance(row, dict):
            continue
        fingerprint = row.get('fingerprint')
        if fingerprint and isinstance(fingerprint, str):
            index[fingerprint] = overload_fields(row)
    return index


def _assign_bandwidth_overload(relay, availability, fields=None):
    from .stability_utils import BANDWIDTH_AVAILABILITY_KEY
    relay[BANDWIDTH_AVAILABILITY_KEY] = availability
    for present_key, value_key, relay_key in (
        ('ratelimits_present', 'ratelimits', 'overload_ratelimits'),
        ('fd_present', 'fd', 'overload_fd_exhausted'),
    ):
        if fields and fields[present_key]:
            relay[relay_key] = fields[value_key]
        else:
            relay.pop(relay_key, None)


def apply_bandwidth_overload_fields(relays, bandwidth_data):
    """Copy this generation's bandwidth overload fields onto details relays.

    Absent keys are removed, including values left by an earlier response.
    Each relay's ``_bandwidth_overload_availability`` is ``loaded``,
    ``no_record``, or ``unavailable``. Malformed values are copied through so
    evaluation can tell them from a field that was not in the document.
    """
    index = bandwidth_overload_index(bandwidth_data)
    for relay in relays or []:
        if not isinstance(relay, dict):
            continue
        if index is None:
            _assign_bandwidth_overload(relay, 'unavailable')
        else:
            fields = index.get(relay.get('fingerprint'))
            _assign_bandwidth_overload(
                relay, 'loaded' if fields else 'no_record', fields)
