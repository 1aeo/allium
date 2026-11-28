"""
File: consensus_evaluation.py

Format consensus evaluation data for templates.
Provides display-ready formatting of directory authority consensus evaluation data.

OPTIMIZATION: Leverages existing utilities from the codebase:
- BandwidthFormatter from bandwidth_formatter.py for bandwidth display
- format_percentage_from_fraction from string_utils.py for WFU percentages
"""

from typing import Dict, List, Optional, Any
from collections import Counter

# Import flag thresholds from centralized module (DRY - single source of truth)
# NOTE: this module keeps its own FLAG_ORDER/_sort_flags (display order:
# Simple/Common → Complex/Rare) which intentionally differs from
# flag_thresholds.sort_flags (canonical alphabetical-ish order).
from .flag_thresholds import (
    SECONDS_PER_DAY,
    GUARD_TK_DEFAULT,
    GUARD_WFU_DEFAULT,
    GUARD_BW_GUARANTEE,
    HSDIR_UPTIME_DEFAULT,
    FAST_BW_GUARANTEE,
    MAX_UNMEASURED_BW_KB,
    VOTE_BW_KB_BYTES,
    BW_SOURCE_MEASURED,
    BW_SOURCE_REPORTED,
    BW_SOURCE_UNMEASURED,
    BW_SOURCE_UNPUBLISHED,
    guard_bw_top_threshold,
    parse_wfu_threshold as _parse_wfu_threshold,
    resolve_voting_total,
    voting_majority,
)

# Import authority data from collector_fetcher
try:
    from .collector_fetcher import (
        AUTHORITY_COUNTRIES,
        get_authority_names,           # All authorities (10) - for display
        get_authority_count,           # All authorities count (10)
        get_voting_authority_names,    # Voting authorities (9) - for consensus
    )
except ImportError:
    AUTHORITY_COUNTRIES = {}
    def get_authority_names():
        return ['bastet', 'dannenberg', 'dizum', 'faravahar', 'gabelmoo', 
                'longclaw', 'maatuska', 'moria1', 'Serge', 'tor26']
    def get_authority_count():
        return 10
    def get_voting_authority_names():
        return ['bastet', 'dannenberg', 'dizum', 'faravahar', 'gabelmoo', 
                'longclaw', 'maatuska', 'moria1', 'tor26']

# Majority for a relay is resolve_voting_total(): more than half of that relay's total.
# For display of all authorities, use get_authority_count() (10).
# Serge has Authority flag but doesn't vote.

# Reuse existing bandwidth formatter instead of duplicating logic
# (shared cached instances, keyed by use_bits)
try:
    from ..bandwidth_formatter import _get_formatter as _get_bw_formatter
except ImportError:
    _get_bw_formatter = None

# WFU, day, and threshold text live in string_utils, next to decimals_keeping_below.
try:
    from ..string_utils import (
        format_days as _format_days,
        format_wfu_display as _format_wfu_display,
        _format_tk_requirement,
        _format_wfu_requirement,
        _threshold_summary,
    )
except ImportError:
    def _format_days(seconds, decimals=1, suffix='d', fallback='N/A', threshold=None):
        return fallback if seconds is None else f"{seconds / 86400:.{decimals}f}{suffix}"

    def _format_wfu_display(wfu, threshold=None, decimals=1, fallback='N/A'):
        return fallback if wfu is None else f"{float(wfu) * 100:.{decimals}f}%"

    def _format_wfu_requirement(value):
        return f"≥{float(value) * 100:.0f}%"

    def _format_tk_requirement(seconds):
        return f"≥{float(seconds) / 86400:.0f} days"

    def _threshold_summary(details, key, formatter):
        return None

# Import relay_diagnostics at module level (PERF: avoid in-function import on ~10k calls)
try:
    from ..relay_diagnostics import generate_issues_from_consensus as _generate_issues_impl
except ImportError:
    _generate_issues_impl = None  # Fallback handled in _identify_issues


# ============================================================================
# BACKWARD COMPATIBILITY ALIASES - Constants now imported from flag_thresholds.py
# ============================================================================
# These are aliases for the imported constants to maintain backward compatibility
FAST_BW_MINIMUM = FAST_BW_GUARANTEE  # 100 KB/s minimum for Fast flag
DEFAULT_WFU_THRESHOLD = GUARD_WFU_DEFAULT  # 98% uptime for Guard


# ============================================================================
# LOCAL HELPER FUNCTIONS - Reduce code duplication within this module
# ============================================================================
def _hsdir_prereqs(detail) -> bool:
    """Fast, Stable and V2Dir, from the compact flag or an older three-key detail."""
    if 'prereqs' in detail:
        return bool(detail['prereqs'])
    return bool(detail.get('has_fast') and detail.get('has_stable') and detail.get('has_v2dir'))


def _hsdir_stricter_note(flag_thresholds) -> str:
    """[Stricter] note for published hsdir-wfu / hsdir-tk. Built once per thresholds dict."""
    if not flag_thresholds:
        return ''
    cached = getattr(_hsdir_stricter_note, '_cached', None)
    if cached is not None and cached[0] is flag_thresholds:
        return cached[1]
    names, wfu_max, tk_max = [], 0, 0
    for auth_name, thresholds in flag_thresholds.items():
        wfu = _parse_wfu_threshold(thresholds.get('hsdir-wfu')) or 0
        tk = thresholds.get('hsdir-tk') or 0
        if not wfu and not tk:
            continue
        names.append(auth_name)
        wfu_max, tk_max = max(wfu_max, wfu), max(tk_max, tk)
    parts = []
    if wfu_max:
        parts.append(f"{wfu_max * 100:.0f}% WFU")
    if tk_max:
        parts.append(f"{_format_days(tk_max)} Time Known")
    note = _format_stricter_threshold(sorted(names), ' and ≥'.join(parts))
    _hsdir_stricter_note._cached = (flag_thresholds, note)
    return note


def _port_in_rules(rules: list, port: int) -> bool:
    """Check if a port is covered by a list of exit policy rules.

    Onionoo exit_policy_summary rules are strings like:
    '80', '443', '80-443', '1-65535'
    """
    for rule in rules:
        if '-' in str(rule):
            try:
                start, end = str(rule).split('-')
                if int(start) <= port <= int(end):
                    return True
            except (ValueError, IndexError):
                continue
        else:
            try:
                if int(rule) == port:
                    return True
            except ValueError:
                continue
    return False


def _format_v2dir_display(dir_address: str, has_v2dir_flag: bool) -> str:
    """Format V2Dir flag display string.
    
    V2Dir requires DirPort OR tunnelled-dir-server.
    If relay has V2Dir flag but no DirPort, it must have tunnelled-dir-server.
    """
    if dir_address:
        port = dir_address.split(':')[-1] if ':' in dir_address else dir_address
        return f'DirPort: {port}'
    elif has_v2dir_flag:
        return 'Tunnelled: Yes (no DirPort)'
    else:
        return 'No DirPort, no tunnelled-dir-server'


def _analyze_exit_policy(exit_policy_summary: dict) -> dict:
    """Analyze exit policy for Exit flag eligibility.

    Per Tor dir-spec Section 3.4.2: Exit flag requires allowing exits to at least
    one /8 address space on BOTH port 80 AND port 443.

    Args:
        exit_policy_summary: From Onionoo relay['exit_policy_summary']
            Format: {'accept': ['80', '443', '6667'], 'reject': [...]}
            or: {'reject': ['25', '119', ...]}  (implicit accept-all minus rejects)

    Returns:
        dict with: allows_80, allows_443, eligible, display
    """
    if not exit_policy_summary:
        return {'allows_80': False, 'allows_443': False,
                'eligible': False, 'display': 'No exit policy'}

    accept_rules = exit_policy_summary.get('accept', [])
    reject_rules = exit_policy_summary.get('reject', [])

    # Onionoo exit_policy_summary format:
    # - If 'accept' key exists: only listed ports are allowed
    # - If only 'reject' key exists: all ports allowed EXCEPT listed ones
    if accept_rules:
        allows_80 = _port_in_rules(accept_rules, 80)
        allows_443 = _port_in_rules(accept_rules, 443)
    elif reject_rules:
        allows_80 = not _port_in_rules(reject_rules, 80)
        allows_443 = not _port_in_rules(reject_rules, 443)
    else:
        allows_80 = False
        allows_443 = False

    eligible = allows_80 and allows_443

    p80 = 'Yes' if allows_80 else 'No'
    p443 = 'Yes' if allows_443 else 'No'
    display = f"Port 80: {p80} | Port 443: {p443}"

    return {
        'allows_80': allows_80,
        'allows_443': allows_443,
        'eligible': eligible,
        'display': display,
    }


# Empty stats result - reused constant to avoid dict recreation
_EMPTY_DA_STATS = {
    'primary_value': None, 'primary_count': 0, 'has_majority': False,
    'min_value': None, 'median_value': None, 'max_value': None,
    'primary_display': 'N/A', 'min_display': 'N/A',
    'median_display': 'N/A', 'max_display': 'N/A',
    'has_variation': False,
    'voting_count': 0,      # Number of authorities that provided this value
    'total_possible': 0,    # Total authorities that could vote
}

def _compute_da_value_stats(values: list, format_func, total_possible: int = 9, threshold: float = None) -> dict:
    """
    Compute majority/median, min, max statistics for DA-measured values.
    
    Per Tor dir-spec: majority = ≥5/9 authorities agreeing on same value.
    If no majority exists, fall back to median.
    
    Args:
        values: List of raw values (one per authority that reported)
        format_func: Function to format the value for display (e.g., _format_wfu_display)
        total_possible: Total number of authorities that could vote (9 for most metrics)
        threshold: Optional threshold value - if provided, computes how many values meet it
                   (used for time metrics where exact value agreement is rare)
    
    Returns:
        dict with: primary_value (majority or median), primary_count, has_majority,
                   voting_count, total_possible, min_value, median_value, max_value,
                   meets_threshold_count (if threshold provided)
    """
    # Filter out None values in single pass
    values = [v for v in values if v is not None]
    if not values:
        return {**_EMPTY_DA_STATS, 'total_possible': total_possible}
    
    # Sort once - reuse for min, max, median
    sorted_values = sorted(values)
    voting_count = len(sorted_values)  # How many authorities actually provided values
    min_value = sorted_values[0]
    max_value = sorted_values[-1]
    
    # Median from sorted list
    mid = voting_count // 2
    median_value = (sorted_values[mid - 1] + sorted_values[mid]) / 2 if voting_count % 2 == 0 else sorted_values[mid]
    
    # Check for majority (≥5 per Tor spec)
    value_counts = Counter(values)
    most_common_value, most_common_count = value_counts.most_common(1)[0]
    
    # Same rule as a flag: more than half of the authorities, not a fixed 5.
    has_majority = most_common_count >= voting_majority(total_possible)
    
    # Primary value: majority if exists, else median
    if has_majority:
        primary_value = most_common_value
        primary_count = most_common_count
    else:
        primary_value = median_value
        # Count how many authorities have exactly the median value
        # (median may be calculated, so could be 0, 1, or more)
        primary_count = value_counts.get(median_value, 0)
    
    # If threshold provided, count how many values meet it
    # (useful for time metrics where exact agreement is rare but threshold comparison matters)
    meets_threshold_count = None
    if threshold is not None:
        meets_threshold_count = sum(1 for v in values if v >= threshold)
    
    return {
        'primary_value': primary_value,
        'primary_count': primary_count,
        'has_majority': has_majority,
        'min_value': min_value,
        'median_value': median_value,
        'max_value': max_value,
        'primary_display': format_func(primary_value),
        'min_display': format_func(min_value),
        'median_display': format_func(median_value),
        'max_display': format_func(max_value),
        'has_variation': min_value != max_value,
        'voting_count': voting_count,       # Total authorities that provided values
        'total_possible': total_possible,   # Total authorities that could vote
        'meets_threshold_count': meets_threshold_count,  # How many meet threshold (if provided)
    }


# Canonical flag ordering for consistent display across all relay pages
# Order: Simple/Common → Complex/Rare
# Running, Valid (basic) → V2Dir (~100% software cap) → Fast, Stable (perf) → HSDir, Guard, Exit (complex)
FLAG_ORDER = [
    'Running',    # Relay is reachable (basic)
    'Valid',      # Verified, allowed in network (basic)
    'V2Dir',      # Supports directory protocol v2+ (~100% of relays)
    'Fast',       # Bandwidth in top 7/8ths or ≥100 KB/s (performance)
    'Stable',     # Sufficient uptime/MTBF (performance)
    'HSDir',      # Hidden service directory (requires Fast+Stable)
    'Guard',      # Can be used as entry guard (requires Fast+Stable+V2Dir)
    'Exit',       # Can be used as exit node (policy-based)
    'Authority',  # Special: directory authority
    'MiddleOnly', # Restricted to middle position only (negative flag)
    'BadExit',    # Flagged as misbehaving exit
    'NoEdConsensus',  # Doesn't support ed25519
    'StaleDesc',  # Descriptor is old
]

# Pre-computed map for O(1) flag ordering lookup (instead of O(n) list.index())
FLAG_ORDER_MAP = {flag: idx for idx, flag in enumerate(FLAG_ORDER)}


def _sort_flags(flags: list) -> list:
    """Sort flags in canonical order for consistent display. O(n log n) with O(1) key lookup."""
    if not flags:
        return []
    
    # Use pre-computed map for O(1) lookup instead of FLAG_ORDER.index() which is O(n)
    max_order = len(FLAG_ORDER)
    return sorted(flags, key=lambda f: FLAG_ORDER_MAP.get(f, max_order + ord(f[0].lower()) if f else 999))


def format_relay_consensus_evaluation(
    evaluation: dict,
    flag_thresholds: dict = None,
    current_flags: list = None,
    observed_bandwidth: int = 0,
    use_bits: bool = False,
    relay_uptime: float = None,
    version: str = None,
    recommended_version: bool = None,
    exit_policy_summary: dict = None,
    dir_address: str = None,
    include_issues: bool = True,
) -> dict:
    """
    Format relay consensus evaluation for template display.
    
    Args:
        evaluation: Raw evaluation from CollectorFetcher.get_relay_consensus_evaluation()
        flag_thresholds: Optional flag threshold data
        current_flags: List of flags the relay currently has (from Onionoo)
        observed_bandwidth: Relay's observed bandwidth in bytes/s (from Onionoo). Only the
                           issues use it, for the Guard bandwidth check when the votes give
                           no per-authority details.
        use_bits: If True, format bandwidth in bits (Mbit/s), otherwise bytes (MB/s).
                  Should match the allium runtime --bits flag.
        relay_uptime: Relay's current uptime in seconds (from Onionoo last_restarted).
                      This is the relay's self-reported uptime, same for all authorities.
                      Used for Stable flag comparison against each authority's stable-uptime threshold.
        version: Tor version string running on the relay (from Onionoo).
        recommended_version: Whether the version is recommended (from Onionoo).
        exit_policy_summary: Relay's exit policy summary from Onionoo (for Exit flag analysis).
                            Format: {'accept': ['80', '443']} or {'reject': ['25', '119']}.
        dir_address: Relay's directory address from Onionoo (for V2Dir flag analysis).
                    Format: "IP:Port" string or None.
        include_issues: When False, leave ``issues`` empty so the caller can
            run generate_issues_from_consensus once and share that list.
            The relay page does this: diagnostics and this dict show the
            same issues, and the second copy was a full extra pass per relay.
        
    Returns:
        dict: Formatted evaluation ready for template rendering
    """
    if not evaluation:
        return {
            'available': False,
            'error': 'No evaluation data available',
            'in_consensus': False,
        }
    if evaluation.get('error'):
        return {
            'available': False,
            'error': evaluation.get('error', 'No evaluation data available'),
            'in_consensus': False,
        }
    
    current_flags = current_flags or []
    total_authorities, majority_required = resolve_voting_total(evaluation.get('total_authorities'))
    
    relay_values = _format_relay_values(
        evaluation, flag_thresholds, observed_bandwidth, use_bits, relay_uptime,
        exit_policy_summary, current_flags=current_flags, version=version,
        recommended_version=recommended_version, dir_address=dir_address)
    ipv6 = relay_values['ipv6']
    formatted = {
        'available': True,
        'fingerprint': evaluation.get('fingerprint', ''),
        'in_consensus': evaluation.get('in_consensus', False),
        'vote_count': evaluation.get('vote_count', 0),
        'total_authorities': total_authorities,
        'majority_required': majority_required,
        
        # Relay values (consumed by flag_requirements_table builder below)
        'relay_values': relay_values,
        
        # Per-authority voting details
        'authority_table': _format_authority_table_enhanced(
            evaluation, flag_thresholds, observed_bandwidth, use_bits, relay_uptime, ipv6=ipv6),
        
        # Flag eligibility summary (actual flag assignments)
        'flag_summary': _format_flag_summary(evaluation, observed_bandwidth),
        
        # Reachability summary
        'reachability_summary': _format_reachability_summary(evaluation, ipv6),
        
        # Bandwidth summary - pass use_bits
        'bandwidth_summary': _format_bandwidth_summary(evaluation, use_bits),
        
        # Issues (advice removed - was computed but never consumed by templates).
        # The relay-page path passes include_issues=False and fills this from
        # the single diagnostics pass.
        'issues': _identify_issues(
            evaluation, current_flags, observed_bandwidth, version, recommended_version
        ) if include_issues else [],
    }
    
    # Add pre-computed flag requirements table (Phase 4 optimization)
    # This moves complex template conditionals to Python for better performance
    formatted['flag_requirements_table'] = _format_flag_requirements_table(
        formatted['relay_values'], 
        formatted
    )
    
    # Pre-compute eligible flags display data (DRY optimization)
    # Moves repeated color mapping and flag display logic from template to Python
    formatted['eligible_flags_display'] = _format_eligible_flags_display(formatted)
    
    # Export tooltip constants for template use
    formatted['tooltips'] = {
        'flags': FLAG_TOOLTIPS,
        'sources': SOURCE_TOOLTIPS,
        'status': STATUS_TOOLTIPS,
    }
    
    # Export color constants for template use
    formatted['status_colors'] = STATUS_COLORS
    
    return formatted


def _format_relay_values(consensus_data: dict, flag_thresholds: dict = None, observed_bandwidth: int = 0, use_bits: bool = False, relay_uptime: float = None, exit_policy_summary: dict = None, current_flags: list = None, version: str = None, recommended_version: bool = None, dir_address: str = None) -> dict:
    """
    Format relay values summary for the Summary table.
    Shows your relay's values vs consensus thresholds.
    
    Args:
        consensus_data: Raw consensus evaluation data
        flag_thresholds: Flag threshold data  
        observed_bandwidth: Unused; Fast and Guard bandwidth come from each authority's
                           vote. Kept for API compatibility.
        use_bits: If True, format bandwidth in bits (Mbit/s), otherwise bytes (MB/s)
        relay_uptime: Relay's current uptime in seconds (from Onionoo last_restarted).
                      Used for Stable uptime comparison.
        exit_policy_summary: Relay's exit policy summary from Onionoo (for Exit flag analysis).
        current_flags: Relay's current flags from Onionoo (for V2Dir/Running/Valid display).
        version: Tor version string from Onionoo (for Valid flag display).
        recommended_version: Whether version is recommended from Onionoo (for Valid flag display).
        dir_address: Relay's directory address from Onionoo (for V2Dir flag display).
    """
    current_flags = current_flags or []
    authority_votes = consensus_data.get('authority_votes') or []
    if not isinstance(authority_votes, list):
        authority_votes = []
    flag_eligibility = consensus_data.get('flag_eligibility') or {}
    if not isinstance(flag_eligibility, dict):
        flag_eligibility = {}
    reachability = consensus_data.get('reachability') or {}
    if not isinstance(reachability, dict):
        reachability = {}
    total_authorities, _ = resolve_voting_total(consensus_data.get('total_authorities'))
    
    # Collect ALL values from all authorities for DA-measured metrics
    # This enables computing majority, min, median, max statistics
    all_wfu_values = []
    all_tk_values = []
    all_mtbf_values = []
    
    for vote in authority_votes:
        if not isinstance(vote, dict):
            continue
        if vote.get('wfu') is not None:
            all_wfu_values.append(vote['wfu'])
        if vote.get('tk') is not None:
            all_tk_values.append(vote['tk'])
        if vote.get('mtbf') is not None:
            all_mtbf_values.append(vote['mtbf'])
    
    # Compute WFU stats (threshold is consistent across authorities)
    wfu_stats = _compute_da_value_stats(
        all_wfu_values, lambda value: _format_wfu_display(value, threshold=GUARD_WFU_DEFAULT),
        total_authorities, threshold=DEFAULT_WFU_THRESHOLD)
    
    # TK and MTBF stats computed after threshold collection (thresholds vary per authority)
    # Placeholder - will be computed after threshold loop
    tk_stats = None
    mtbf_stats = None
    
    # Use WFU majority value as the primary display value
    relay_wfu = wfu_stats['primary_value']
    
    # Calculate threshold ranges from flag_thresholds (single pass)
    # Track both actual values set AND defaults for authorities that don't set values
    guard_wfu_threshold = DEFAULT_WFU_THRESHOLD
    guard_tk_threshold = GUARD_TK_DEFAULT
    # Lowest published guard-tk. Display uses this so a higher outlier cannot
    # let a miss of a lower bar print as if it had met it (7.96 days must not
    # become 8.0d beside an 8-day bar). The meets count still uses the max,
    # and per-authority rows use their own bar.
    published_guard_tk = []
    
    guard_bw_values = []
    stable_uptime_values = []
    stable_mtbf_values = []
    fast_speed_values = []
    
    # Track per-threshold statistics for showing min/max and authority counts
    fast_speed_by_auth = {}  # auth_name -> value
    stable_mtbf_by_auth = {}  # auth_name -> value for MTBF outlier detection
    stable_uptime_by_auth = {}  # auth_name -> value for uptime threshold tracking
    
    if flag_thresholds:
        for auth_name, thresholds in flag_thresholds.items():
            # Guard thresholds
            if 'guard-wfu' in thresholds:
                val = _parse_wfu_threshold(thresholds['guard-wfu'])
                if val:
                    guard_wfu_threshold = max(guard_wfu_threshold, val)
            if 'guard-tk' in thresholds:
                published = thresholds['guard-tk'] or 0
                guard_tk_threshold = max(guard_tk_threshold, published)
                if published:
                    published_guard_tk.append(published)
            guard_bw_top = guard_bw_top_threshold(thresholds)
            if guard_bw_top is not None:
                guard_bw_values.append(guard_bw_top)
            # Stable thresholds
            if 'stable-uptime' in thresholds:
                stable_uptime_values.append(thresholds['stable-uptime'])
                stable_uptime_by_auth[auth_name] = thresholds['stable-uptime']
            if 'stable-mtbf' in thresholds:
                stable_mtbf_values.append(thresholds['stable-mtbf'])
                stable_mtbf_by_auth[auth_name] = thresholds['stable-mtbf']
            # Fast thresholds - track per authority
            if 'fast-speed' in thresholds:
                fast_speed_values.append(thresholds['fast-speed'])
                fast_speed_by_auth[auth_name] = thresholds['fast-speed']
    
    # Calculate Stable MTBF typical threshold early (needed for stats computation)
    # MTBF thresholds vary per authority; use median as representative threshold
    stable_mtbf_typical = sorted(stable_mtbf_values)[len(stable_mtbf_values)//2] if stable_mtbf_values else 0
    
    # Now compute TK and MTBF stats with threshold comparison.
    # Display against the lowest published guard-tk (else the 8-day default).
    # The count uses the max, and is replaced by each authority's own tk_met
    # once guard details exist.
    guard_tk_display = min(published_guard_tk) if published_guard_tk else GUARD_TK_DEFAULT
    tk_stats = _compute_da_value_stats(
        all_tk_values, lambda value: _format_days(value, threshold=guard_tk_display),
        total_authorities, threshold=guard_tk_threshold)
    
    # MTBF: Use median authority threshold for comparison
    mtbf_stats = _compute_da_value_stats(all_mtbf_values, _format_days, total_authorities,
                                         threshold=stable_mtbf_typical if stable_mtbf_typical else None)
    
    # Set relay values from stats
    relay_tk = tk_stats['primary_value']

    # HSDir uptime: the vote stands in once Fast, Stable and V2Dir passed.
    # An authority still missing one of those is judged by the relay-reported uptime,
    # and only when that vote also has Running and Valid. Without them the authority
    # never applied the 96-hour check. Older details omit the two flags and still count.
    hsdir_eligibility = flag_eligibility.get('hsdir', {})
    hsdir_details = hsdir_eligibility.get('details') or []
    uptime_ok = relay_uptime is not None and relay_uptime >= HSDIR_UPTIME_DEFAULT
    if hsdir_details:
        hsdir_uptime_meets_count = sum(
            1 for detail in hsdir_details
            if detail.get('assigned') or (
                uptime_ok and not _hsdir_prereqs(detail)
                and detail.get('has_running', True) and detail.get('has_valid', True)))
    else:
        hsdir_uptime_meets_count = hsdir_eligibility.get('assigned_count', 0)
    hsdir_strict_note = _hsdir_stricter_note(flag_thresholds)
    
    # Calculate Fast speed statistics
    # Most authorities use ~102 KB/s, moria1 uses ~1 MB/s
    fast_speed_max = max(fast_speed_values) if fast_speed_values else FAST_BW_GUARANTEE
    fast_speed_typical = sorted(fast_speed_values)[len(fast_speed_values)//2] if fast_speed_values else FAST_BW_GUARANTEE
    fast_speed_strict_auths = [name for name, val in fast_speed_by_auth.items() if val > fast_speed_typical * 2]
    
    # Calculate Stable MTBF statistics for outlier detection
    # Most authorities have similar thresholds, but moria1 may differ significantly
    stable_mtbf_min = min(stable_mtbf_values) if stable_mtbf_values else 0
    stable_mtbf_max = max(stable_mtbf_values) if stable_mtbf_values else 0
    # stable_mtbf_typical already computed above for threshold stats
    # Find authorities with significantly stricter MTBF requirements (>5x typical = outlier)
    stable_mtbf_strict_auths = [name for name, val in stable_mtbf_by_auth.items() if stable_mtbf_typical > 0 and val > stable_mtbf_typical * 5]
    
    # Calculate Stable Uptime statistics
    # stable-uptime threshold is compared against relay's self-reported uptime (from descriptor)
    stable_uptime_min = min(stable_uptime_values) if stable_uptime_values else 0
    stable_uptime_max = max(stable_uptime_values) if stable_uptime_values else 0
    stable_uptime_typical = sorted(stable_uptime_values)[len(stable_uptime_values)//2] if stable_uptime_values else 0
    # Find authorities with significantly stricter uptime requirements (>2x typical = outlier)
    stable_uptime_strict_auths = [name for name, val in stable_uptime_by_auth.items() if stable_uptime_typical > 0 and val > stable_uptime_typical * 2]
    
    # Check relay uptime against each authority's stable-uptime threshold
    # relay_uptime comes from Onionoo (relay's self-reported uptime from last_restarted)
    stable_uptime_meets_count = 0
    if relay_uptime is not None and stable_uptime_values:
        stable_uptime_meets_count = sum(1 for ut in stable_uptime_values if relay_uptime >= ut)
    stable_uptime_meets_all = stable_uptime_meets_count == len(stable_uptime_values) if stable_uptime_values else False
    
    # Guard top-25% cutoffs across authorities
    bw_formatter = lambda v: _format_bandwidth_value(v, use_bits)
    guard_bw_range = _format_range(guard_bw_values, bw_formatter) if guard_bw_values else 'N/A'
    
    # Calculate Stable analysis
    stable_meets_count = flag_eligibility.get('stable', {}).get('eligible_count', 0)
    stable_meets_all = stable_meets_count == total_authorities
    
    # Extract Guard prerequisite flag counts from flag_eligibility
    # Per Tor dir-spec Section 3.4.2: Guard requires Fast, Stable, and V2Dir flags
    guard_details = flag_eligibility.get('guard', {}).get('details', [])
    guard_prereq_fast_count = sum(1 for d in guard_details if d.get('has_fast', False))
    guard_prereq_stable_count = sum(1 for d in guard_details if d.get('has_stable', False))
    guard_prereq_v2dir_count = sum(1 for d in guard_details if d.get('has_v2dir', False))
    
    # Fast and Guard bandwidth: each authority's own vs its own thresholds
    # (collector_fetcher._analyze_flag_eligibility)
    fast_details = flag_eligibility.get('fast', {}).get('details', [])
    fast_meets_count = flag_eligibility.get('fast', {}).get('eligible_count', 0)
    guard_bw_meets_count = sum(1 for d in guard_details if d.get('bw_met'))
    # The eligibility row's count is each authority's own wfu_met / tk_met, the
    # same numbers the warning uses. The median stays in the value cell.
    guard_wfu_met_count = guard_tk_met_count = None
    guard_wfu_requirement = guard_tk_requirement = None
    if guard_details:
        guard_wfu_met_count = sum(1 for d in guard_details if d.get('wfu_met'))
        guard_tk_met_count = sum(1 for d in guard_details if d.get('tk_met'))
        # The parenthetical on the value cell is this threshold count, not how
        # many authorities published one identical number.
        wfu_stats = {**wfu_stats, 'meets_threshold_count': guard_wfu_met_count,
                     'threshold_count_is_status': True}
        tk_stats = {**tk_stats, 'meets_threshold_count': guard_tk_met_count,
                    'threshold_count_is_status': True}
        guard_wfu_requirement = _threshold_summary(
            guard_details, 'wfu_threshold', _format_wfu_requirement)
        guard_tk_requirement = _threshold_summary(
            guard_details, 'tk_threshold', _format_tk_requirement)
    
    # IPv4/IPv6 reachability. IPv6 state comes from vote 'a' lines, not from the
    # descriptor address (see _classify_ipv6_reachability).
    ipv4_reachable_count = _as_count(reachability.get('ipv4_reachable_count'))
    ipv6_view = _classify_ipv6_reachability(reachability, total_authorities)
    
    # Exit policy analysis (from Onionoo exit_policy_summary)
    exit_analysis = _analyze_exit_policy(exit_policy_summary)
    
    # Pre-extract flag counts to avoid duplicate .get() chains in the return dict
    _middleonly_count = flag_eligibility.get('middleonly', {}).get('assigned_count', 0)
    _badexit_count = flag_eligibility.get('badexit', {}).get('assigned_count', 0)
    
    return {
        # Stats dicts passed to eligibility table formatter
        'wfu_stats': wfu_stats,
        'tk_stats': tk_stats,
        'mtbf_stats': mtbf_stats,
        
        # Median comparison. The flag row uses guard_*_met_count when details exist.
        'wfu_meets': relay_wfu is not None and relay_wfu >= guard_wfu_threshold,
        'tk_meets': relay_tk is not None and relay_tk >= guard_tk_threshold,
        'guard_wfu_met_count': guard_wfu_met_count,
        'guard_tk_met_count': guard_tk_met_count,
        'guard_wfu_requirement': guard_wfu_requirement,
        'guard_tk_requirement': guard_tk_requirement,
        'tk_days_needed': (guard_tk_threshold - (relay_tk or 0)) / SECONDS_PER_DAY if relay_tk and relay_tk < guard_tk_threshold else 0,
        
        # Guard BW eligibility (each authority's own bandwidth)
        'guard_bw_value_html': _format_flag_bandwidth_html(guard_details, 'bw_value', 'bw_source', use_bits),
        'guard_bw_guarantee_display': _format_bandwidth_value(GUARD_BW_GUARANTEE, use_bits),
        'guard_bw_range': guard_bw_range,
        'guard_bw_meets_count': guard_bw_meets_count,
        
        # Guard prerequisite flag counts
        'guard_prereq_fast_count': guard_prereq_fast_count,
        'guard_prereq_stable_count': guard_prereq_stable_count,
        'guard_prereq_v2dir_count': guard_prereq_v2dir_count,
        
        # Stable MTBF
        'stable_mtbf_meets_all': stable_meets_all,
        'stable_mtbf_meets_count': stable_meets_count,
        'stable_mtbf_min_display': _format_days(stable_mtbf_min),
        'stable_mtbf_max_display': _format_days(stable_mtbf_max),
        'stable_mtbf_typical_display': _format_days(stable_mtbf_typical),
        'stable_mtbf_strict_auths': stable_mtbf_strict_auths,
        
        # Stable Uptime (relay_uptime is same for all authorities, thresholds vary)
        'stable_uptime': relay_uptime,
        'stable_uptime_display': _format_days(relay_uptime) if relay_uptime else 'N/A',
        'stable_uptime_meets_count': stable_uptime_meets_count,
        'stable_uptime_meets_all': stable_uptime_meets_all,
        'stable_uptime_min_display': _format_days(stable_uptime_min),
        'stable_uptime_max_display': _format_days(stable_uptime_max),
        'stable_uptime_typical_display': _format_days(stable_uptime_typical),
        'stable_uptime_strict_auths': stable_uptime_strict_auths,
        
        # Fast flag (each authority's own bandwidth vs its fast-speed)
        'fast_value_html': _format_flag_bandwidth_html(fast_details, 'speed_value', 'speed_source', use_bits),
        'fast_threshold_display': _format_bandwidth_value(fast_speed_typical, use_bits),
        'fast_meets_count': fast_meets_count,
        'fast_speed_max_display': _format_bandwidth_value(fast_speed_max, use_bits),
        'fast_speed_strict_auths': fast_speed_strict_auths,
        
        # HSDir eligibility (prereq counts are Guard's; both read the same votes)
        'hsdir_prereq_stable_count': guard_prereq_stable_count,
        'hsdir_prereq_fast_count': guard_prereq_fast_count,
        'hsdir_prereq_v2dir_count': guard_prereq_v2dir_count,
        'hsdir_uptime_meets_count': hsdir_uptime_meets_count,
        'hsdir_strict_note': hsdir_strict_note,
        
        'running_ipv4_count': ipv4_reachable_count,
        'running_ipv6_count': ipv6_view['reachable_count'],
        'running_ipv6_tested': ipv6_view['tested_total'],
        'running_has_ipv6': ipv6_view['show_fraction'],
        'ipv6': ipv6_view,
        
        # Exit policy
        'exit_allows_80': exit_analysis['allows_80'],
        'exit_allows_443': exit_analysis['allows_443'],
        'exit_eligible': exit_analysis['eligible'],
        'exit_policy_display': exit_analysis['display'],
        'exit_assigned_count': flag_eligibility.get('exit', {}).get('assigned_count', 0),
        
        # MiddleOnly / BadExit detection (Onionoo flag too: relay_diagnostics raises the issue from it)
        'middleonly_flagged': _middleonly_count > 0 or 'MiddleOnly' in current_flags,
        'middleonly_count': flag_eligibility.get('middleonly', {}).get('assigned_count', '?'),  # '?': votes have no entry
        'badexit_flagged': _badexit_count > 0 or 'BadExit' in current_flags,
        'badexit_count': flag_eligibility.get('badexit', {}).get('assigned_count', '?'),
        
        # V2Dir flag
        'v2dir_has_flag': 'V2Dir' in current_flags,
        'v2dir_dir_address': dir_address or '',
        'v2dir_has_dirport': bool(dir_address),
        'v2dir_display': _format_v2dir_display(dir_address, 'V2Dir' in current_flags),
    }


# ============================================================================
# FLAG REQUIREMENTS TABLE - Pre-computed data for template efficiency
# ============================================================================

# Tooltip constants for DRY - defined once, used in both Python and templates
FLAG_TOOLTIPS = {
    'guard': "Entry Guard: First hop in Tor circuits. Requires high uptime (WFU>=98%), sufficient age (TK>=8d), and bandwidth (>=2MB/s or top 25%).",
    'stable': "Suitable for long-lived connections. Requires sufficient MTBF and uptime to handle persistent streams.",
    'fast': "High bandwidth relay. Requires >=100 KB/s or in top 7/8 of network bandwidth.",
    'hsdir': "Hidden Service Directory: Stores and serves hidden service descriptors. Requires V2Dir (tunnelled-dir-server), Stable, Fast flags, and 96 hours of uptime as each authority sees it.",
    'running': "Relay is reachable: Directory Authority successfully connected to relay's OR port.",
    'valid': "Relay is verified: Not blacklisted, has valid descriptor, and properly configured. Does not require a recommended Tor version.",
    'v2dir': "Supports directory protocol v2+: Can serve directory information to clients.",
    'exit': "Exit node: Can relay traffic to the regular internet.",
    'authority': "Directory Authority: Votes on network consensus.",
    'middleonly': "MiddleOnly: Relay restricted to middle position only. Removes Exit, Guard, HSDir, V2Dir flags and adds BadExit. Assigned by authorities for suspicious behavior, Sybil risk, or policy violations. (Tor 0.4.7.2+)",
    'badexit': "Flagged as misbehaving exit node.",
}

METRIC_TOOLTIPS = {
    'wfu_guard': "Weighted Fractional Uptime: Measures relay reliability with recent uptime weighted more heavily. Required >=98% for Guard flag. Source: Dir. Auth. vote files.",
    'tk_guard': "How long Directory Authorities have tracked this relay. Required >=8 days for Guard flag to prevent Sybil attacks. Source: Dir. Auth. vote files.",
    'bw_guard': "Bandwidth each authority uses for Guard: its bandwidth scanner's measurement if it has one, otherwise the relay-reported bandwidth (or 0 if the authority ignores unmeasured relays). Required: at least AuthDirGuardBWGuarantee (2 MB in tor's units = 2,097,152 bytes, compared as 2,097 KB/s) OR that authority's top-25% cutoff. Source: CollecTor vote files.",
    'mtbf_stable': "Mean Time Between Failures: Average uptime between restarts/crashes. Higher = more reliable for long-lived connections. Source: Dir. Auth. vote files.",
    'uptime_stable': "Current session uptime since last restart. Compared against each authority's stable-uptime threshold. Source: Relay descriptor.",
    'speed_fast': "Bandwidth each authority uses for Fast: its bandwidth scanner's measurement if it has one, otherwise the relay-reported bandwidth (or 0 if the authority ignores unmeasured relays). Required: at least that authority's fast-speed, which is AuthDirFastGuarantee (100 KB in tor's units = 102,400 bytes, voted as 102 KB/s) or the top-7/8 cutoff if lower. Source: CollecTor vote files.",
    'uptime_hsdir': "Uptime as each authority sees it: the relay's reported uptime, or how long that authority has reached the relay without a break if that is shorter. Required >=96 hours (MinUptimeHidServDirectoryV2). Votes don't publish the authority's figure, so an authority that voted Fast, Stable and V2Dir but not HSDir counts as below. Source: relay descriptor and CollecTor vote files.",
    'policy_exit': "Exit policy must allow traffic to at least one /8 address space on both port 80 AND port 443 per Tor dir-spec Section 3.4.2. Source: Onionoo exit_policy_summary.",
    'middleonly': "Security restriction assigned by Directory Authorities. MiddleOnly relays cannot serve as Guard, Exit, or HSDir. Removes Exit, Guard, HSDir, V2Dir flags and adds BadExit. Source: CollecTor vote files.",
    'badexit': "Misbehaving exit node flagged by Directory Authorities. Traffic manipulation, SSL stripping, content injection, or DNS manipulation detected. Also assigned automatically with MiddleOnly. Source: CollecTor vote files.",
    'running_ipv4': "IPv4 reachability: Directory Authority must successfully connect to relay's IPv4 ORPort within 45 minutes. Source: CollecTor vote files (presence of relay in vote = reachable).",
    'running_ipv6': (
        "IPv6 reachability from directory authorities with AuthDirHasIPv6Connectivity. "
        "An 'a' line means that authority reached the IPv6 ORPort. No 'a' line from an authority "
        "that does not test IPv6 means not tested. No 'a' line from one that does, after the relay "
        "published an IPv6 ORPort, means the test failed. Source: CollecTor votes. "
        "Allium does not connect to the relay."
    ),
    'version_valid': "Valid = not blacklisted, has valid descriptor, and properly configured. Assigned by Directory Authorities. Does not require a recommended Tor version per dir-spec. Source: CollecTor vote files.",
    'v2dir_capability': "Relay needs open DirPort OR tunnelled-dir-server line in descriptor, and DirCache not disabled. Required for Guard flag. Source: Onionoo dir_address / relay descriptor.",
}

SOURCE_TOOLTIPS = {
    'da': "Directory Authority Measured: Value measured by Dir. Authorities from CollecTor vote files.",
    'relay': "Relay Reported: Value self-reported by the relay in its descriptor.",
}

STATUS_TOOLTIPS = {
    'meets': "Relay meets or exceeds threshold for all/majority of Directory Authorities. Flag will be assigned.",
    'partial': "Relay meets threshold for some but not all authorities. May receive flag depending on which authorities agree.",
    'below': "Relay does not meet threshold. Flag will not be assigned until requirements are met.",
    'not_tested': "No directory authority vote contains an IPv6 reachability test for this relay. "
                  "Authorities with AuthDirHasIPv6Connectivity include an 'a' line only when they reach the "
                  "IPv6 ORPort. Allium does not run that test.",
}

# Color constants
STATUS_COLORS = {
    'meets': '#28a745',
    'partial': '#856404', 
    'below': '#dc3545',
    'not_tested': '#6c757d',
}

# Map Bootstrap status classes to internal status keys (for get_flag_color lookup)
_STATUS_CLASS_TO_KEY = {'success': 'meets', 'warning': 'partial'}

# Eligible flag order (lowercase version of FLAG_ORDER subset for eligibility display)
# Running, Valid (basic) → V2Dir (~100%) → Fast, Stable (perf) → HSDir, Guard, Exit (complex)
ELIGIBLE_FLAG_ORDER = ['running', 'valid', 'v2dir', 'fast', 'stable', 'hsdir', 'guard', 'exit']


def _get_status_color(status_class: str) -> str:
    """Convert status_class to hex color. DRY helper."""
    if status_class == 'success':
        return STATUS_COLORS['meets']
    elif status_class == 'warning':
        return STATUS_COLORS['partial']
    else:
        return STATUS_COLORS['below']


def _format_eligible_flags_display(diag: dict) -> dict:
    """
    Pre-compute eligible flags display data for template efficiency.
    
    Moves repeated color mapping and flag iteration from template to Python.
    This is a DRY optimization - the same logic was repeated 5+ times in Jinja2.
    
    Flag order: Running → Valid → V2Dir → Fast → Stable → HSDir → Guard → Exit
    (Simple/Common → Complex/Rare: V2Dir is software capability ~100%, before performance metrics)
    
    Returns:
        dict with:
        - flags: list of flag display dicts in correct order (name, count, total, color, tooltip)
        - eligible_count: number of flags with majority (>=5/9)
        - vote_flags: empty list (for backwards compatibility)
    """
    flag_summary = diag.get('flag_summary', {})
    vote_count = diag.get('vote_count', 0)
    total_authorities = diag.get('total_authorities', 9)
    majority_required = diag.get('majority_required', 5)
    
    # Build ordered list of all flags in correct order:
    # Running → Valid → V2Dir → Fast → Stable → HSDir → Guard → Exit
    flags = []
    eligible_count = 0
    
    # Helper to add vote-based flag
    def add_vote_flag(flag_name):
        nonlocal eligible_count
        display_name = 'V2Dir' if flag_name == 'v2dir' else flag_name.capitalize()
        if vote_count >= majority_required:
            eligible_count += 1
        flags.append({
            'name': display_name,
            'key': flag_name,
            'count': vote_count,
            'total': total_authorities,
            'color': STATUS_COLORS['meets'],  # Always green if in consensus
            'tooltip': FLAG_TOOLTIPS.get(flag_name, f'{display_name} flag'),
        })
    
    # Helper to add eligibility-based flag
    def add_eligibility_flag(flag_name):
        nonlocal eligible_count
        flag_data = flag_summary.get(flag_name)
        if flag_data is None:
            return
        display_name = 'HSDir' if flag_name == 'hsdir' else flag_name.capitalize()
        status_color = _get_status_color(flag_data.get('status_class', 'danger'))
        flag_eligible_count = flag_data.get('eligible_count', 0)
        if flag_eligible_count >= majority_required:
            eligible_count += 1
        flags.append({
            'name': display_name,
            'key': flag_name,
            'count': flag_eligible_count,
            'total': flag_data.get('total_authorities', total_authorities),
            'color': status_color,
            'tooltip': FLAG_TOOLTIPS.get(flag_name, f'{display_name} flag'),
        })
    
    # Build flags in order: Running → Valid → V2Dir → Fast → Stable → HSDir → Guard → Exit
    # V2Dir comes before Fast/Stable because it's a software capability (~100%) not performance
    add_vote_flag('running')      # 1. Running (vote-based, basic)
    add_vote_flag('valid')        # 2. Valid (vote-based, basic)
    add_vote_flag('v2dir')        # 3. V2Dir (vote-based, ~100% of relays have it)
    add_eligibility_flag('fast')  # 4. Fast (eligibility-based, performance)
    add_eligibility_flag('stable')# 5. Stable (eligibility-based, performance)
    add_eligibility_flag('hsdir') # 6. HSDir (eligibility-based, requires Fast+Stable)
    add_eligibility_flag('guard') # 7. Guard (eligibility-based, requires Fast+Stable+V2Dir)
    add_eligibility_flag('exit')  # 8. Exit (eligibility-based, policy-based)
    
    return {
        'flags': flags,
        'eligible_count': eligible_count,
        'flag_order': FLAG_ORDER,
    }


def _format_stricter_threshold(strict_auths: list, max_display: str) -> str:
    """Format stricter threshold exception HTML snippet."""
    if not strict_auths:
        return ''
    return f'<br><span class="al-text-small-note al-status-warning">[Stricter] {", ".join(strict_auths)}: ≥{max_display}</span>'


# Status text lookup (avoid repeated conditionals)
_STATUS_TEXT = {'meets': 'Meets', 'partial': 'Partial', 'below': 'Below', 'not_tested': 'Not tested'}


def _get_status_text(status: str, extra: str = '', da_count: int = None, da_total: int = None) -> str:
    """Get display text for status with optional DA agreement count and extra info.
    
    Args:
        status: 'meets', 'partial', or 'below'
        extra: Optional suffix (e.g., ' (≥100 KB/s)')
        da_count: Number of authorities that agree relay passes (Option A)
        da_total: Total number of authorities
    """
    base = _STATUS_TEXT.get(status, 'Below')
    if da_count is not None and da_total is not None:
        return f'{base} ({da_count}/{da_total} DA){extra}'
    return f'{base}{extra}'


def _vote_threshold(threshold: str, majority: int, total: int) -> str:
    """Append dynamic vote threshold requirement to a threshold string.
    
    Adds '(≥M/T DA)' showing how many authorities must agree.
    Both majority and total are dynamic from the consensus.
    """
    return f'{threshold} (≥{majority}/{total} DA)'


def _format_da_value_html(stats: dict, source_label: str = 'DA') -> str:
    """Format a directory-authority value: the repeated value, or the median.

    The parenthetical is that exact-value count. WFU and Time Known pass
    ``threshold_count_is_status`` so it is instead how many cleared the bar,
    the same count as the status cell. The word Majority is only used when
    that count is the repeated value. Five authorities at 100% while eight
    clear 98% is a median, labeled with 8/9 above threshold.
    """
    voting_count = stats.get('voting_count', 0)
    total_possible = stats.get('total_possible', 9)
    primary_count = stats.get('primary_count', 0)
    has_majority = stats.get('has_majority', False)
    meets_threshold = stats.get('meets_threshold_count')
    status_count = meets_threshold is not None and stats.get('threshold_count_is_status')
    counts_match = not status_count or primary_count == meets_threshold
    show_majority = has_majority and counts_match

    if meets_threshold is not None and (status_count or not show_majority):
        parenthetical = f'{meets_threshold}/{total_possible} {source_label} above threshold'
    elif show_majority:
        parenthetical = f'{primary_count}/{total_possible} {source_label}'
    else:
        parenthetical = f'{primary_count}/{total_possible} {source_label}, No Majority'

    label = 'Majority' if show_majority else 'Median'
    line1 = (f'<span class="al-text-small-muted">{label}:</span> '
             f'<strong>{stats["primary_display"]}</strong> '
             f'<span class="al-text-small-muted">({parenthetical})</span>')
    if not stats.get('has_variation'):
        return line1
    vote_clarification = f'({voting_count}/{total_possible} {source_label}, Voting / Total Eligible)'
    if has_majority:
        spread = (f'Min/Med/Max: {stats["min_display"]} / {stats["median_display"]} / '
                  f'{stats["max_display"]}')
    else:
        spread = f'Min/Max: {stats["min_display"]} / {stats["max_display"]}'
    return line1 + f'<br><span class="al-text-small-muted">{spread} {vote_clarification}</span>'


def _format_relay_value_html(value_display: str) -> str:
    """Format relay-reported value (single source - the relay itself)."""
    return f'<strong>{value_display}</strong> <span class="al-text-small-muted">(R)</span>'


# Per bandwidth source: marker after a per-authority value (legend under the Per-Authority
# table), label in the flag rows, and tooltip for the bandwidth an authority judged Fast/Guard by
_BW_SOURCES = {
    BW_SOURCE_MEASURED: ('M', 'measured',
                         "{authority}'s bandwidth scanner measured this relay (Measured= in its vote)."),
    BW_SOURCE_REPORTED: ('R', 'relay-reported', "{authority} has no measurement for this relay, so it uses the "
                                                "relay-reported bandwidth (Bandwidth= in its vote)."),
    BW_SOURCE_UNMEASURED: ('U', 'unmeasured, counted as 0', (
        "{authority} has no current measurement for this relay and ignores relay-reported bandwidth "
        "(ignoring-advertised-bws=1), so it counts the relay as 0, unless it still has a measurement "
        "from an earlier bandwidth file (kept up to 3 days).")),
    BW_SOURCE_UNPUBLISHED: ('', 'not published', (
        "{authority}'s vote doesn't show the bandwidth it judges this relay by: it has no Measured= for it "
        "and ignores relay-reported bandwidth (ignoring-advertised-bws=1), yet it voted Fast or its vote has "
        "no Measured= values at all, so it uses a measurement kept from an earlier bandwidth file (0 if none).")),
}


def _cons_wt_title(authority: str, source: str, counts: bool, vote_kb: int, use_bits: bool = False) -> str:
    """Tooltip for one vote's input to the consensus weight (dir-spec "Computing a consensus")."""
    if source == BW_SOURCE_MEASURED:
        return (f"Measured={vote_kb} (KB/s) in {authority}'s vote: its bandwidth scanner's measurement. "
                "The consensus weight is the median of the Measured= values.")
    if counts:
        cap = _format_bandwidth_value(MAX_UNMEASURED_BW_KB * VOTE_BW_KB_BYTES, use_bits)
        return (f"Relay-reported Bandwidth={vote_kb} (KB/s) in {authority}'s vote. Fewer than 3 authorities "
                f"measured this relay, so the consensus weight is the median of these values, capped at {cap} "
                "(maxunmeasuredbw) while 3 or more authorities publish measurements.")
    return (f"{authority} has no measurement for this relay. Its vote lists the relay-reported "
            f"Bandwidth={vote_kb} (KB/s), which doesn't count toward the consensus weight while 3 or more "
            "authorities measure the relay.")


def _format_flag_bandwidth_html(details: list, value_key: str, source_key: str, use_bits: bool = False) -> str:
    """Bandwidth each authority judged a flag by, grouped by where it came from.

    Example: '256 Kbit/s – 1.8 Mbit/s (5 DA measured)<br>6.8 Mbit/s (3 DA relay-reported)
    <br>faravahar: not published'
    """
    lines = []
    for source, (_, label, _) in _BW_SOURCES.items():
        group = [d for d in details if d.get(source_key) == source]
        values = sorted(d[value_key] for d in group if d.get(value_key) is not None)
        if values:
            low, high = (_format_bandwidth_value(v, use_bits) for v in (values[0], values[-1]))
            shown = low if low == high else f'{low} – {high}'
            lines.append(f'<strong>{shown}</strong> <span class="al-text-small-muted">({len(values)} DA {label})</span>')
        elif group:
            names = ', '.join(d.get('authority', '?') for d in group)
            lines.append(f'<span class="al-text-small-muted">{names}: {label}</span>')
    return '<br>'.join(lines) or 'N/A'


def _count_status(count: int, majority: int, total: int) -> str:
    """'meets' if every authority agrees, 'partial' with a majority, else 'below'."""
    if count >= total:
        return 'meets'
    return 'partial' if count >= majority else 'below'


def _majority_status(count: int, required: int) -> str:
    """Get 'meets' or 'below' status based on majority threshold. DRY helper."""
    return 'meets' if count >= required else 'below'


def _make_row(flag: str, flag_tooltip: str, flag_color: str, metric: str, metric_tooltip: str,
              value: str, value_source: str, threshold: str, status: str, 
              status_text: str = None, rowspan: int = 0, *, anchor: str) -> dict:
    """Build a table row dict with all display values. DRY helper for _format_flag_requirements_table."""
    if status_text is None:
        status_text = _get_status_text(status)
    return {
        'flag': flag,
        'flag_tooltip': flag_tooltip,
        'flag_color': flag_color,
        'metric': metric,
        'metric_tooltip': metric_tooltip,
        'value': value,
        'value_source': value_source,
        'value_source_tooltip': SOURCE_TOOLTIPS.get(value_source, ''),
        'threshold': threshold,
        'status': status,
        'status_text': status_text,
        'status_color': STATUS_COLORS[status],
        'status_tooltip': STATUS_TOOLTIPS[status],
        'rowspan': rowspan,
        'anchor': anchor,  # relay_diagnostics links here
    }


def _make_prereq_row(parent_flag: str, parent_tooltip: str, parent_color: str,
                     prereq_flag: str, count: int, total: int, majority: int,
                     rowspan: int = 0, threshold_override: str = None,
                     value_detail: str = None) -> dict:
    """Build a prerequisite row dict. DRY helper for Guard/HSDir prereq rows.
    
    If threshold_override is provided, shows the actual flag's threshold
    (e.g. Fast's bandwidth threshold) instead of a generic authority count.
    value_detail (HTML) goes under the count, e.g. the bandwidth that decided Fast.
    """
    status = _majority_status(count, majority)
    threshold = threshold_override or f'≥{majority}/{total} DA assigned flag'
    value = f'{count}/{total} DA assigned {prereq_flag}'
    if value_detail:
        value += f'<br>{value_detail}'
    return _make_row(
        flag=parent_flag,
        flag_tooltip=parent_tooltip,
        flag_color=parent_color,
        metric=f'Prereq: {prereq_flag}',
        metric_tooltip=f'{parent_flag} requires the {prereq_flag} flag.',
        value=value,
        value_source='da',
        threshold=threshold,
        status=status,
        status_text=_get_status_text(status, da_count=count, da_total=total),
        rowspan=rowspan,
        anchor=f'flag-{parent_flag}-prereq-{prereq_flag}'.lower(),
    )


def _format_flag_requirements_table(rv: dict, diag: dict) -> list:
    """
    Pre-compute flag requirements table data for template efficiency.
    
    Returns a list of row dictionaries with all display values and colors pre-computed.
    This moves complex Jinja2 conditionals to Python for better performance.
    """
    if not rv or not diag:
        return []
    
    total_authorities, majority_required = resolve_voting_total(diag.get('total_authorities'))
    flag_summary = diag.get('flag_summary', {})
    
    def get_flag_color(flag_name: str) -> str:
        """Get color for flag column based on eligibility status."""
        status_class = flag_summary.get(flag_name.lower(), {}).get('status_class', 'danger')
        return STATUS_COLORS.get(_STATUS_CLASS_TO_KEY.get(status_class, 'below'), STATUS_COLORS['below'])
    
    rows = []
    
    # Pre-fetch stats dicts for cleaner code
    wfu_stats = rv.get('wfu_stats', _EMPTY_DA_STATS)
    tk_stats = rv.get('tk_stats', _EMPTY_DA_STATS)
    mtbf_stats = rv.get('mtbf_stats', _EMPTY_DA_STATS)
    
    # ========== FLAG ORDER: Running → Valid → V2Dir → Fast → Stable → HSDir → Guard → Exit ==========
    # Matches Eligible Flags horizontal row order.
    # Most common/basic flags first, then performance, then flags with dependencies.
    
    # ========== Running flag (1-2 rows) ==========
    # IPv4 is always shown. The IPv6 row, when ipv6.show_row is set, reuses the
    # same classification as the health box (label, status, threshold).
    running_tooltip = FLAG_TOOLTIPS['running']
    running_ipv4 = rv.get('running_ipv4_count', 0)
    ipv6 = rv.get('ipv6') or {}
    running_rowspan = 2 if ipv6.get('show_row') else 1
    ipv4_status = _majority_status(running_ipv4, majority_required)
    running_color = STATUS_COLORS[ipv4_status]
    
    rows.append(_make_row(
        'Running', running_tooltip, running_color,
        'IPv4 Reachability', METRIC_TOOLTIPS.get('running_ipv4', ''),
        f'{running_ipv4}/{total_authorities} authorities reached relay',
        'da',
        f'≥{majority_required}/{total_authorities} DA ORPort reachable',
        ipv4_status,
        _get_status_text(ipv4_status, da_count=running_ipv4, da_total=total_authorities),
        rowspan=running_rowspan,
        anchor='flag-running-ipv4-reachability',
    ))
    if ipv6.get('show_row'):
        rows.append(_make_row(
            'Running', running_tooltip, running_color,
            'IPv6 Reachability', METRIC_TOOLTIPS.get('running_ipv6', ''),
            ipv6['flag_value'], 'da', ipv6['flag_threshold'], ipv6['flag_status'],
            ipv6['flag_status_text'], anchor='flag-running-ipv6-reachability',
        ))
    
    # ========== Valid flag (1 row) ==========
    # Per dir-spec: Valid = not blacklisted + valid descriptor + properly configured.
    # Version is NOT a requirement for Valid. A relay can have Valid while running
    # a non-recommended version. We show DA vote count like other flags.
    valid_tooltip = FLAG_TOOLTIPS['valid']
    valid_da_count = diag.get('vote_count', 0)
    
    if valid_da_count >= majority_required:
        valid_status = 'meets'
    elif valid_da_count > 0:
        valid_status = 'partial'
    else:
        valid_status = 'below'
    valid_color = STATUS_COLORS[valid_status]
    
    rows.append(_make_row(
        'Valid', valid_tooltip, valid_color,
        'Descriptor', 'Not blacklisted, has valid descriptor, properly configured relay. Assigned by Directory Authorities. Does not require a recommended Tor version. Source: CollecTor vote files.',
        f'{valid_da_count}/{total_authorities} authorities assigned Valid',
        'da',
        _vote_threshold(f'Not blacklisted + valid descriptor', majority_required, total_authorities),
        valid_status,
        _get_status_text(valid_status, da_count=valid_da_count, da_total=total_authorities),
        rowspan=1,
        anchor='flag-valid-descriptor',
    ))
    
    # ========== V2Dir flag (1 row) ==========
    # Per dir-spec: V2Dir = DirPort OR tunnelled-dir-server.
    # Required for Guard flag. Most modern relays have V2Dir automatically.
    v2dir_tooltip = FLAG_TOOLTIPS['v2dir']
    v2dir_has_flag = rv.get('v2dir_has_flag', False)
    v2dir_display = rv.get('v2dir_display', 'Unknown')
    
    v2dir_status = 'meets' if v2dir_has_flag else 'below'
    v2dir_color = STATUS_COLORS[v2dir_status]
    v2dir_da_count = rv.get('guard_prereq_v2dir_count', 0)
    
    v2dir_threshold = _vote_threshold('Tunnelled directory via ORPort or DirPort', majority_required, total_authorities)
    rows.append(_make_row(
        'V2Dir', v2dir_tooltip, v2dir_color,
        'DirPort Available', METRIC_TOOLTIPS.get('v2dir_capability', ''),
        _format_relay_value_html(v2dir_display),
        'relay',
        v2dir_threshold,
        v2dir_status,
        _get_status_text(v2dir_status, da_count=v2dir_da_count, da_total=total_authorities),
        rowspan=1,
        anchor='flag-v2dir-dirport-available',
    ))
    
    # Fast flag (1 row)
    fast_color = get_flag_color('fast')
    fast_da_count = rv.get('fast_meets_count', 0)
    fast_status = _count_status(fast_da_count, majority_required, total_authorities)
    fast_threshold = (_vote_threshold(f"≥{rv.get('fast_threshold_display', 'N/A')} "
                                      f"(AuthDirFastGuarantee, or the top-7/8 cutoff if lower)",
                                      majority_required, total_authorities)
        + _format_stricter_threshold(rv.get('fast_speed_strict_auths', []), rv.get('fast_speed_max_display', '')))
    fast_value_html = rv.get('fast_value_html', 'N/A')
    rows.append(_make_row('Fast', FLAG_TOOLTIPS['fast'], fast_color, 'Speed', METRIC_TOOLTIPS['speed_fast'],
                          fast_value_html, 'da',
                          fast_threshold, fast_status,
                          _get_status_text(fast_status, da_count=fast_da_count, da_total=total_authorities),
                          rowspan=1, anchor='flag-fast-speed'))
    # The "requires Fast flag" issues link to the prereq rows, so they repeat the
    # bandwidth each authority judged Fast by.
    fast_detail = fast_value_html if fast_value_html != 'N/A' else None
    
    # Stable flag (2 rows) - using DRY helper
    stable_color = get_flag_color('stable')
    stable_tooltip = FLAG_TOOLTIPS['stable']
    mtbf_meets_count = rv.get('stable_mtbf_meets_count', 0)
    mtbf_status = 'meets' if rv.get('stable_mtbf_meets_all') else ('partial' if mtbf_meets_count >= majority_required else 'below')
    mtbf_threshold = (_vote_threshold(f"≥{rv.get('stable_mtbf_min_display', 'N/A')} - {rv.get('stable_mtbf_typical_display', 'N/A')} (varies)", majority_required, total_authorities)
        + _format_stricter_threshold(rv.get('stable_mtbf_strict_auths', []), rv.get('stable_mtbf_max_display', '')))
    rows.append(_make_row('Stable', stable_tooltip, stable_color, 'MTBF', METRIC_TOOLTIPS['mtbf_stable'],
                          _format_da_value_html(mtbf_stats), 'da', mtbf_threshold, mtbf_status,
                          _get_status_text(mtbf_status, da_count=mtbf_meets_count, da_total=total_authorities),
                          rowspan=2, anchor='flag-stable-mtbf'))
    
    # Stable Row 2: Uptime - using DRY helper
    uptime_meets_count = rv.get('stable_uptime_meets_count', 0)
    if rv.get('stable_uptime') is None:
        uptime_status = 'below'
    elif rv.get('stable_uptime_meets_all'):
        uptime_status = 'meets'
    elif uptime_meets_count >= majority_required:
        uptime_status = 'partial'
    else:
        uptime_status = 'below'
    uptime_threshold = (_vote_threshold(f"≥{rv.get('stable_uptime_min_display', 'N/A')} - {rv.get('stable_uptime_typical_display', 'N/A')} (varies)", majority_required, total_authorities)
        + _format_stricter_threshold(rv.get('stable_uptime_strict_auths', []), rv.get('stable_uptime_max_display', '')))
    rows.append(_make_row('Stable', stable_tooltip, stable_color, 'Uptime', METRIC_TOOLTIPS['uptime_stable'],
                          _format_relay_value_html(rv.get('stable_uptime_display', 'N/A')), 'relay',
                          uptime_threshold, uptime_status,
                          _get_status_text(uptime_status, da_count=uptime_meets_count, da_total=total_authorities),
                          anchor='flag-stable-uptime'))
    
    # HSDir flag (4 rows: 3 prereqs + uptime)
    # Per Tor source (voteflags.c): HSDir requires Stable, Fast, AND V2Dir
    # (supports_tunnelled_dir_requests = tunnelled-dir-server in descriptor)
    hsdir_color = get_flag_color('hsdir')
    hsdir_tooltip = FLAG_TOOLTIPS['hsdir']
    hsdir_prereq_stable = rv.get('hsdir_prereq_stable_count', 0)
    hsdir_prereq_fast = rv.get('hsdir_prereq_fast_count', 0)
    hsdir_prereq_v2dir = rv.get('hsdir_prereq_v2dir_count', 0)
    
    # Row 1-3: Prerequisites (order matches Guard: Fast → Stable → V2Dir)
    rows.append(_make_prereq_row('HSDir', hsdir_tooltip, hsdir_color, 'Fast',
                                  hsdir_prereq_fast, total_authorities, majority_required, rowspan=4,
                                  threshold_override=fast_threshold, value_detail=fast_detail))
    rows.append(_make_prereq_row('HSDir', hsdir_tooltip, hsdir_color, 'Stable', 
                                  hsdir_prereq_stable, total_authorities, majority_required,
                                  threshold_override=mtbf_threshold))
    rows.append(_make_prereq_row('HSDir', hsdir_tooltip, hsdir_color, 'V2Dir',
                                  hsdir_prereq_v2dir, total_authorities, majority_required,
                                  threshold_override=v2dir_threshold))
    
    # Row 4: Uptime, same layout as Stable's Uptime row (relay-reported value, DA count)
    hsdir_uptime_meets = rv.get('hsdir_uptime_meets_count', 0)
    hsdir_uptime_status = _count_status(hsdir_uptime_meets, majority_required, total_authorities)
    hsdir_uptime_threshold = (_vote_threshold('≥96h as each authority sees it (MinUptimeHidServDirectoryV2)',
                                              majority_required, total_authorities)
                              + rv.get('hsdir_strict_note', ''))
    rows.append(_make_row('HSDir', hsdir_tooltip, hsdir_color, 'Uptime', METRIC_TOOLTIPS['uptime_hsdir'],
                          _format_relay_value_html(rv.get('stable_uptime_display', 'N/A')), 'relay',
                          hsdir_uptime_threshold, hsdir_uptime_status,
                          _get_status_text(hsdir_uptime_status, da_count=hsdir_uptime_meets, da_total=total_authorities),
                          anchor='flag-hsdir-uptime'))
    
    # Guard flag (6 rows: 3 prereqs + 3 metrics)
    # Per Tor dir-spec: Guard requires Fast, Stable, and V2Dir flags (3 deps)
    guard_color = get_flag_color('guard')
    guard_tooltip = FLAG_TOOLTIPS['guard']
    guard_prereq_fast = rv.get('guard_prereq_fast_count', 0)
    guard_prereq_stable = rv.get('guard_prereq_stable_count', 0)
    guard_prereq_v2dir = rv.get('guard_prereq_v2dir_count', 0)
    
    # Row 1-3: Prerequisites - show actual flag thresholds
    rows.append(_make_prereq_row('Guard', guard_tooltip, guard_color, 'Fast',
                                  guard_prereq_fast, total_authorities, majority_required, rowspan=6,
                                  threshold_override=fast_threshold, value_detail=fast_detail))
    rows.append(_make_prereq_row('Guard', guard_tooltip, guard_color, 'Stable',
                                  guard_prereq_stable, total_authorities, majority_required,
                                  threshold_override=mtbf_threshold))
    rows.append(_make_prereq_row('Guard', guard_tooltip, guard_color, 'V2Dir',
                                  guard_prereq_v2dir, total_authorities, majority_required,
                                  threshold_override=v2dir_threshold))
    
    def count_status(met_count, meets, stats, median_extra=''):
        """Per-authority count when the votes recorded it, else the median comparison."""
        if met_count is not None:
            return _count_status(met_count, majority_required, total_authorities), met_count, ''
        status = 'meets' if meets else 'below'
        extra = median_extra if status != 'meets' else ''
        return status, stats.get('meets_threshold_count', 0) or 0, extra

    # WFU and Time Known use the same count as the warning. The median stays in
    # the value cell. "need N more days" is that median, so only the fallback uses it.
    wfu_status, guard_wfu_da_count, _ = count_status(
        rv.get('guard_wfu_met_count'), rv.get('wfu_meets'), wfu_stats)
    wfu_requirement = rv.get('guard_wfu_requirement') or '≥98%'
    rows.append(_make_row('Guard', guard_tooltip, guard_color, 'WFU', METRIC_TOOLTIPS['wfu_guard'],
                          _format_da_value_html(wfu_stats), 'da',
                          _vote_threshold(wfu_requirement, majority_required, total_authorities),
                          wfu_status,
                          _get_status_text(wfu_status, da_count=guard_wfu_da_count, da_total=total_authorities),
                          anchor='flag-guard-wfu'))

    tk_median_extra = ''
    if not rv.get('tk_meets') and rv.get('tk_days_needed', 0) > 0:
        tk_median_extra = f" (need {rv['tk_days_needed']:.1f} more days)"
    tk_status, guard_tk_da_count, tk_extra = count_status(
        rv.get('guard_tk_met_count'), rv.get('tk_meets'), tk_stats, tk_median_extra)
    tk_requirement = rv.get('guard_tk_requirement') or '≥8 days'
    rows.append(_make_row('Guard', guard_tooltip, guard_color, 'Time Known', METRIC_TOOLTIPS['tk_guard'],
                          _format_da_value_html(tk_stats), 'da',
                          _vote_threshold(tk_requirement, majority_required, total_authorities),
                          tk_status,
                          _get_status_text(tk_status, tk_extra, da_count=guard_tk_da_count, da_total=total_authorities),
                          anchor='flag-guard-time-known'))
    
    # Row 6: Bandwidth (using DRY helper)
    guard_bw_da_count = rv.get('guard_bw_meets_count', 0)
    bw_status = _count_status(guard_bw_da_count, majority_required, total_authorities)
    bw_threshold = _vote_threshold(
        f"≥{rv.get('guard_bw_guarantee_display', 'N/A')} (AuthDirGuardBWGuarantee) "
        f"OR top 25% (≥{rv.get('guard_bw_range', 'N/A')})",
        majority_required, total_authorities)
    rows.append(_make_row('Guard', guard_tooltip, guard_color, 'Bandwidth', METRIC_TOOLTIPS['bw_guard'],
                          rv.get('guard_bw_value_html', 'N/A'), 'da',
                          bw_threshold, bw_status,
                          _get_status_text(bw_status, da_count=guard_bw_da_count, da_total=total_authorities),
                          anchor='flag-guard-bandwidth'))
    
    # ========== Exit flag (1 row) ==========
    # Per Tor dir-spec Section 3.4.2: Exit requires allowing exits to ≥1 /8
    # address space on ports 80 AND 443. Unlike Guard (6 rows with prereqs + metrics),
    # Exit has 1 row (policy-based, no numeric thresholds).
    exit_color = get_flag_color('exit')
    exit_tooltip = FLAG_TOOLTIPS['exit']
    
    exit_allows_80 = rv.get('exit_allows_80', False)
    exit_allows_443 = rv.get('exit_allows_443', False)
    exit_eligible = rv.get('exit_eligible', False)
    
    exit_da_count = rv.get('exit_assigned_count', 0)
    if exit_eligible and exit_da_count >= majority_required:
        exit_status = 'meets'
        exit_extra = ''
    elif exit_eligible and exit_da_count > 0:
        exit_status = 'partial'
        exit_extra = ''
    elif exit_allows_80 or exit_allows_443:
        exit_status = 'partial'
        port = '80' if exit_allows_80 else '443'
        exit_extra = f' (only port {port})'
    else:
        exit_status = 'below'
        exit_extra = ''
    
    rows.append(_make_row(
        'Exit', exit_tooltip, exit_color,
        'Exit Policy', METRIC_TOOLTIPS['policy_exit'],
        _format_relay_value_html(rv.get('exit_policy_display', 'N/A')),
        'relay',
        _vote_threshold('Allows ≥1 /8 on ports 80 AND 443', majority_required, total_authorities),
        exit_status,
        _get_status_text(exit_status, exit_extra, da_count=exit_da_count, da_total=total_authorities),
        rowspan=1,
        anchor='flag-exit-exit-policy',
    ))
    
    # ========== MiddleOnly flag (0-1 rows, conditional) ==========
    # Per dir-spec: MiddleOnly restricts relay to middle position only.
    # Effects: removes Exit, Guard, HSDir, V2Dir; adds BadExit.
    # Only shown when relay is flagged — hidden for 99.9% of relays.
    middleonly_flagged = rv.get('middleonly_flagged', False)
    middleonly_count = rv.get('middleonly_count', 0)
    
    if middleonly_flagged:
        rows.append(_make_row(
            'MiddleOnly', FLAG_TOOLTIPS['middleonly'], STATUS_COLORS['below'],
            'Restriction (by DA)', METRIC_TOOLTIPS['middleonly'],
            f'{middleonly_count}/{total_authorities} authorities assigned MiddleOnly',
            'da',
            'Suspicious behavior, Sybil risk, or policy violation',
            'below',
            f'Flagged ({middleonly_count}/{total_authorities} DA)',
            rowspan=1,
            anchor='flag-middleonly-restriction-by-da',
        ))
    
    # ========== BadExit flag (0-1 rows, conditional) ==========
    # Per dir-spec: BadExit marks misbehaving exit nodes.
    # Also assigned automatically when MiddleOnly is set.
    # Only shown when relay is flagged — hidden for most relays.
    badexit_flagged = rv.get('badexit_flagged', False)
    badexit_count = rv.get('badexit_count', 0)
    
    if badexit_flagged:
        rows.append(_make_row(
            'BadExit', FLAG_TOOLTIPS['badexit'], STATUS_COLORS['below'],
            'Restriction (by DA)', METRIC_TOOLTIPS['badexit'],
            f'{badexit_count}/{total_authorities} authorities assigned BadExit',
            'da',
            'Exit traffic manipulation, SSL stripping, or policy violation',
            'below',
            f'Flagged ({badexit_count}/{total_authorities} DA)',
            rowspan=1,
            anchor='flag-badexit-restriction-by-da',
        ))
    
    return rows


def _format_range(values: list, formatter) -> str:
    """Format a range of values."""
    if not values:
        return 'N/A'
    values = [v for v in values if v is not None and v > 0]
    if not values:
        return 'N/A'
    min_val = min(values)
    max_val = max(values)
    if min_val == max_val:
        return formatter(min_val)
    return f"{formatter(min_val)}-{formatter(max_val)}"


def _format_authority_table_enhanced(consensus_data: dict, flag_thresholds: dict = None,
                                     observed_bandwidth: int = 0, use_bits: bool = False,
                                     relay_uptime: float = None, ipv6: dict = None) -> List[dict]:
    """
    Format authority votes into table rows with threshold comparison.
    
    Args:
        consensus_data: Raw consensus evaluation data
        flag_thresholds: Dict of per-authority flag thresholds
        observed_bandwidth: Unused; each authority's Fast and Guard bandwidth comes from its
                           vote (flag_eligibility). Kept for API compatibility.
        use_bits: If True, format bandwidth in bits (Mbit/s), otherwise bytes (MB/s)
        relay_uptime: Relay's current uptime in seconds (from Onionoo last_restarted).
                      Same value for all authorities (relay's self-reported uptime).
    """
    authority_votes = consensus_data.get('authority_votes') or []
    if not isinstance(authority_votes, list):
        authority_votes = []
    if ipv6 is None:
        ipv6 = _classify_ipv6_reachability(
            consensus_data.get('reachability'), consensus_data.get('total_authorities'))
    show_ipv6 = ipv6['show_ipv6']
    
    # Compute flag consensus using shared function (avoid duplicate logic)
    consensus = compute_flag_consensus(authority_votes)
    unanimous_flags = consensus['unanimous_flags']
    partial_flags = consensus['partial_flags']
    
    # Hoist constant computations out of per-authority loop
    # These values are identical for all 9 authorities
    _guard_bw_guarantee_display = _format_bandwidth_value(GUARD_BW_GUARANTEE, use_bits)
    _stable_uptime_display = _format_days(relay_uptime) if relay_uptime else 'N/A'
    # Consensus weight comes from Measured= when 3+ authorities measured the relay
    weight_from_measured = not (consensus_data.get('bandwidth') or {}).get('unmeasured', False)
    # Each authority's Fast and Guard bandwidth verdicts (collector_fetcher._analyze_flag_eligibility)
    eligibility = consensus_data.get('flag_eligibility', {})
    fast_by_auth, guard_by_auth = ({d.get('authority'): d for d in eligibility.get(flag, {}).get('details', [])}
                                   for flag in ('fast', 'guard'))
    
    rows = []
    for vote in authority_votes:
        if not isinstance(vote, dict):
            continue
        auth_name = vote.get('authority', 'Unknown')
        thresholds = flag_thresholds.get(auth_name, {}) if flag_thresholds else {}
        
        # Per-authority threshold values
        guard_wfu_threshold = _parse_wfu_threshold(thresholds.get('guard-wfu')) or DEFAULT_WFU_THRESHOLD
        guard_tk_threshold = thresholds.get('guard-tk', GUARD_TK_DEFAULT)
        guard_bw_top25_threshold = guard_bw_top_threshold(thresholds)
        stable_threshold = thresholds.get('stable-uptime', 0)
        stable_mtbf_threshold = thresholds.get('stable-mtbf', 0)
        fast_threshold = thresholds.get('fast-speed', 0)
        
        # Relay's measured values from this authority
        relay_wfu = vote.get('wfu')
        relay_tk = vote.get('tk')
        relay_mtbf = vote.get('mtbf')
        
        # This vote's consensus weight input (KB/s in the vote): Measured= when the
        # weight comes from measurements, else the relay-reported Bandwidth=
        measured_kb = vote.get('measured') if weight_from_measured else None
        cons_wt_source = BW_SOURCE_MEASURED if measured_kb is not None else BW_SOURCE_REPORTED
        cons_wt_kb = measured_kb if measured_kb is not None else vote.get('bandwidth')
        cons_wt = cons_wt_kb * VOTE_BW_KB_BYTES if cons_wt_kb is not None else None
        cons_wt_counts = cons_wt_source == BW_SOURCE_MEASURED or not weight_from_measured
        
        # Bandwidth this authority judged Fast and Guard by
        fast = fast_by_auth.get(auth_name, {})
        flag_bw = fast.get('speed_value')
        flag_bw_display = _format_bandwidth_value(flag_bw, use_bits) if flag_bw is not None else 'not published'
        flag_bw_mark, _, flag_bw_title = _BW_SOURCES.get(fast.get('speed_source'), ('', '', ''))
        flag_bw_title = flag_bw_title.format(authority=auth_name)
        if fast.get('sybil'):
            flag_bw_title += f" {auth_name} lists this relay as Sybil, which clears all its flags."
        
        # Format flags with consensus highlighting info, in canonical order
        authority_flags = _sort_flags(vote.get('flags', []))
        flags_with_consensus = [
            {'name': flag, 'unanimous': flag in unanimous_flags, 'partial': flag in partial_flags}
            for flag in authority_flags
        ]
        
        country_code = AUTHORITY_COUNTRIES.get(auth_name.lower(), '')
        
        rows.append({
            'authority': auth_name,
            'authority_display': f"{auth_name} ({country_code})" if country_code else auth_name,
            'fingerprint': vote.get('fingerprint', ''),
            'voted': vote.get('voted', False),
            
            'flags': authority_flags,
            'flags_with_consensus': flags_with_consensus,
            'flags_display': ', '.join(authority_flags) or 'None',
            
            'is_bw_authority': vote.get('is_bw_authority', False),
            
            'measured': cons_wt,
            'measured_display': _format_bandwidth_value(cons_wt, use_bits),
            'cons_wt_mark': _BW_SOURCES[cons_wt_source][0],
            'cons_wt_counts': cons_wt_counts,
            'cons_wt_title': (_cons_wt_title(auth_name, cons_wt_source, cons_wt_counts, cons_wt_kb, use_bits)
                              if cons_wt_kb is not None else ''),
            'flag_bw_mark': flag_bw_mark,
            'flag_bw_title': flag_bw_title,
            
            'wfu': relay_wfu,
            'wfu_display': _format_wfu_display(relay_wfu, threshold=guard_wfu_threshold),
            'wfu_threshold_display': _format_wfu_display(guard_wfu_threshold, decimals=0),
            'wfu_meets': relay_wfu is not None and relay_wfu >= guard_wfu_threshold,
            
            'tk': relay_tk,
            'tk_display': _format_days(relay_tk, threshold=guard_tk_threshold),
            'tk_threshold_display': _format_days(guard_tk_threshold, decimals=0),
            'tk_meets': relay_tk is not None and relay_tk >= guard_tk_threshold,
            
            # Guard BW: this authority's bandwidth vs guarantee / its top-25% cutoff
            'guard_bw_value_display': flag_bw_display,
            'guard_bw_guarantee_display': _guard_bw_guarantee_display,
            'guard_bw_top25_display': _format_bandwidth_value(guard_bw_top25_threshold, use_bits),
            'guard_bw_meets': guard_by_auth.get(auth_name, {}).get('bw_met', False),
            
            'stable_mtbf_display': _format_days(relay_mtbf),
            'stable_threshold': stable_mtbf_threshold,
            'stable_threshold_display': _format_days(stable_mtbf_threshold),
            'stable_meets': relay_mtbf and relay_mtbf >= stable_mtbf_threshold if stable_mtbf_threshold else True,
            
            # Stable Uptime: relay uptime is constant (hoisted), only threshold varies
            'stable_uptime': relay_uptime,
            'stable_uptime_display': _stable_uptime_display,
            'stable_uptime_threshold': stable_threshold,
            'stable_uptime_threshold_display': _format_days(stable_threshold) if stable_threshold else 'N/A',
            'stable_uptime_meets': relay_uptime and relay_uptime >= stable_threshold if stable_threshold and relay_uptime else None,
            
            'fast_speed_display': flag_bw_display,
            'fast_threshold_display': _format_bandwidth_value(fast_threshold, use_bits),
            'fast_meets': fast.get('eligible', False),
            
            'ipv4_reachable': vote.get('ipv4_reachable', False),
            'ipv6_reachable': vote.get('ipv6_reachable'),
            'ipv6_cell': _ipv6_vote_cell(vote, show_ipv6),
            
            'descriptor_published': vote.get('descriptor_published', 'N/A'),
            'has_staledesc': 'StaleDesc' in authority_flags,
        })
    
    return rows


def compute_flag_consensus(authority_votes: List[dict]) -> dict:
    """
    Compute flag consensus across all authorities.
    
    Returns dict with:
        - unanimous_flags: set of flags all voting authorities agree on
        - partial_flags: set of flags only some authorities assign
        - flag_counts: dict of flag_name -> count of authorities
    """
    if not isinstance(authority_votes, list):
        authority_votes = []
    flag_counts = {}
    for vote in authority_votes:
        if not isinstance(vote, dict) or not vote.get('voted'):
            continue
        flags = vote.get('flags') or []
        if not isinstance(flags, (list, tuple)):
            continue
        for flag in flags:
            flag_counts[flag] = flag_counts.get(flag, 0) + 1
    
    total_voting = sum(1 for v in authority_votes if isinstance(v, dict) and v.get('voted'))
    
    unanimous_flags = {f for f, c in flag_counts.items() if c == total_voting}
    partial_flags = {f for f, c in flag_counts.items() if 0 < c < total_voting}
    
    return {
        'unanimous_flags': unanimous_flags,
        'partial_flags': partial_flags,
        'flag_counts': flag_counts,
        'total_voting': total_voting,
    }


def format_authority_consensus_evaluation(
    authority_status: Dict[str, dict],
    flag_thresholds: Dict[str, dict],
    bw_authorities: List[str]
) -> dict:
    """
    Format authority consensus evaluation for misc-authorities.html dashboard.
    
    Args:
        authority_status: Health status from AuthorityMonitor
        flag_thresholds: Flag thresholds from CollectorFetcher
        bw_authorities: List of authorities running bandwidth scanners
        
    Returns:
        dict: Formatted authority data for template
    """
    formatted = {
        'authorities': [],
        'thresholds_table': _format_thresholds_table(flag_thresholds),
        'summary': {
            'total': len(authority_status),
            'online': sum(1 for s in authority_status.values() if s.get('online')),
            'bw_authorities': len(bw_authorities),
        },
    }
    
    for name, status in sorted(authority_status.items()):
        auth_data = {
            'name': name,
            'online': status.get('online', False),
            'latency_ms': status.get('latency_ms'),
            'latency_class': _get_latency_class(status.get('latency_ms')),
            'error': status.get('error'),
            'is_bw_authority': name in bw_authorities,
            'thresholds': flag_thresholds.get(name, {}),
        }
        formatted['authorities'].append(auth_data)
    
    return formatted


def _format_flag_summary(consensus_data: dict, observed_bandwidth: int = 0) -> dict:
    """
    Format flag eligibility summary.
    
    Shows ACTUAL flag assignments from authorities (not calculated potential eligibility).
    This ensures consistency with the Per-Authority Details table.
    
    Args:
        consensus_data: Raw consensus evaluation data
        observed_bandwidth: Relay's actual observed bandwidth (unused, kept for API compatibility)
    """
    flag_eligibility = consensus_data.get('flag_eligibility', {})
    total_authorities, majority = resolve_voting_total(consensus_data.get('total_authorities'))
    
    summary = {}
    
    # Process flags in order: simple/common → complex/rare
    # Exit and MiddleOnly added to match collector_fetcher._analyze_flag_eligibility()
    for flag_name in ['fast', 'stable', 'hsdir', 'guard', 'exit', 'middleonly', 'badexit']:
        flag_data = flag_eligibility.get(flag_name, {})
        
        # Use assigned_count (actual flag assignments) instead of eligible_count (calculated)
        # This ensures "Eligible Flags" matches the Per-Authority Details table
        eligible_count = flag_data.get('assigned_count', flag_data.get('eligible_count', 0))
        
        if eligible_count == 0:
            status = 'none'
            status_class = 'danger'
            display = f"Not eligible from any authority"
        elif eligible_count < majority:
            status = 'partial'
            status_class = 'warning'
            display = f"Eligible from {eligible_count}/{total_authorities} authorities"
        else:
            status = 'full'
            status_class = 'success'
            display = f"Eligible from {eligible_count}/{total_authorities} authorities"
        
        summary[flag_name] = {
            'eligible_count': eligible_count,
            'total_authorities': total_authorities,
            'status': status,
            'status_class': status_class,
            'display': display,
            'details': flag_data.get('details', []),
        }
    
    return summary


_IPV6_CSS = {
    'success': 'al-status-success',
    'warning': 'al-status-warning',
    'danger': 'al-status-danger',
    'muted': 'al-status-muted',
}
# label, title, note, flag value, flag status, flag status text, flag threshold.
# A fraction row fills the flag fields from the counts instead of this table.
_IPV6_STATIC = {
    'not_tested': (
        'Not tested',
        "This relay publishes an IPv6 ORPort. No directory authority vote contains an "
        "IPv6 reachability test ('a' line). Allium does not connect to the relay.",
        "No authority vote contains an 'a' line test for this relay.",
        'Not tested', 'not_tested', 'Not tested',
        "Published IPv6 ORPort, but no authority vote contains an 'a' line test",
    ),
    'none': (
        'None configured', 'This relay publishes no IPv6 ORPort.', '',
        '', '', '', '',
    ),
    'unreachable': (
        'Unreachable',
        "Onionoo lists this IPv6 ORPort as declared but not confirmed by directory "
        "authorities. No vote in this fetch contains an 'a' line test.",
        'Directory authorities did not confirm the published IPv6 ORPort. '
        'This is a failed confirmation, not an untested address.',
        'Unreachable', 'below', 'Unreachable',
        'Onionoo unreachable_or_addresses: directory authorities did not confirm this IPv6 ORPort',
    ),
}
_IPV6_FRACTION_TITLE = (
    'Directory authorities that test IPv6 and voted for this relay. '
    'A majority is green, fewer is yellow, none is red. Authorities that did not vote are not counted.'
)


def _as_count(value):
    """Non-negative int, or 0 when the value is missing or not a number.

    Bool is rejected: ``int(True)`` is 1, and a JSON boolean is not a count.
    Numeric strings such as ``"7.0"`` count. Infinity and NaN do not.
    """
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return 0
    if isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            return 0
        try:
            value = int(value)
        except (ValueError, OverflowError):
            return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    return 0


def _name_list(value):
    """Unique authority names. A string is not a list of one-character names."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        return []
    names = []
    seen = set()
    for item in value:
        if item is None or isinstance(item, bool):
            continue
        text = str(item).strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            names.append(text)
    return names


def _ipv6_fraction_status(count, tested_total):
    """meets / partial / below for the authorities that actually voted."""
    if tested_total <= 0 or count <= 0:
        return 'below'
    if count >= (tested_total // 2) + 1:
        return 'meets'
    return 'partial'


def _classify_ipv6_reachability(reachability: dict, total_authorities: int = None) -> dict:
    """One IPv6 result for the health line, reachability section, and flag row.

    A vote ``a`` line is a successful test. ``ipv6_tested_count`` counts only
    IPv6-testing authorities that voted for this relay. Legacy aggregates
    without ``ipv6_state`` still use total minus a short not-tested list.
    """
    if not isinstance(reachability, dict):
        reachability = {}
    # No IPv6 fields at all means "unknown", not "0/N failed". An explicit
    # zero still means the authorities that were counted did not reach it.
    _ipv6_fields = (
        'ipv6_state', 'ipv6_reachable_count', 'ipv6_not_tested_authorities',
        'ipv6_tested_count', 'ipv6_failed_authorities',
    )
    has_ipv6_fields = any(key in reachability for key in _ipv6_fields)
    total, _ = resolve_voting_total(
        _as_count(total_authorities) or _as_count(reachability.get('total_authorities')) or None)
    # A list of authorities that reached the relay is a success even when the
    # count field is missing, zero, or a different number.
    reached = _name_list(reachability.get('ipv6_reachable_authorities'))
    count = max(_as_count(reachability.get('ipv6_reachable_count')), len(reached))
    not_tested = _name_list(reachability.get('ipv6_not_tested_authorities'))
    failed = _name_list(reachability.get('ipv6_failed_authorities'))
    state = reachability.get('ipv6_state')
    explicit = state in ('ok', 'failed', 'not_tested', 'none', 'absent')
    recorded = reachability.get('ipv6_tested_count')
    recorded_count = _as_count(recorded) if recorded is not None else 0

    if not has_ipv6_fields:
        state, tested_total, not_tested = 'absent', 0, []
    elif not explicit:
        tested_total = 0 if len(not_tested) > 2 else max(0, total - len(not_tested))
        if len(not_tested) > 2:
            not_tested = []
        if count > 0 and tested_total > 0:
            state = 'ok'
        elif tested_total > 0:
            state = 'failed'
        else:
            state = 'absent'
    elif state in ('not_tested', 'none', 'absent'):
        tested_total = 0
    else:
        tested_total = recorded_count if recorded is not None else max(0, total - len(not_tested))
        tested_total = max(tested_total, count)
    # A recorded success outranks a contradictory label. ok with no success is
    # not a success. not_tested must not hide authorities that voted and missed.
    # none keeps the failed list from the IPv4-only path (those relays did not
    # publish an address, so the omission is not a failure).
    if count > 0 and state in ('failed', 'not_tested', 'none', 'absent'):
        state = 'ok'
        tested_total = max(tested_total, count, recorded_count)
    elif count <= 0 and state == 'ok':
        state = 'failed' if tested_total > 0 else 'absent'
    elif count <= 0 and state == 'not_tested' and failed:
        state = 'failed'
        tested_total = max(tested_total, len(failed), recorded_count)
    if state == 'failed':
        tested_total = max(tested_total, len(failed))

    kind = None
    if state == 'not_tested':
        kind = 'not_tested'
    elif state == 'none':
        kind = 'none'
    elif state == 'failed' and tested_total <= 0 and explicit:
        kind = 'unreachable'
    elif tested_total > 0 and state in ('ok', 'failed'):
        kind = 'fraction'
    if kind in _IPV6_STATIC:
        label, title, note, flag_value, flag_status, flag_text, flag_threshold = _IPV6_STATIC[kind]
        tested_total = 0
        not_tested = []
        status_class = 'danger' if kind == 'unreachable' else 'muted'
        display = label
    elif kind == 'fraction':
        label = f'{count}/{tested_total}'
        title, note = _IPV6_FRACTION_TITLE, ''
        flag_status = _ipv6_fraction_status(count, tested_total)
        flag_value = f'{count}/{tested_total} tested authorities reached relay'
        flag_text = _get_status_text(flag_status, da_count=count, da_total=tested_total)
        majority = (tested_total // 2) + 1
        threshold = (f'≥{majority}/{tested_total} tested (majority)' if tested_total
                     else 'No authorities test IPv6')
        flag_threshold = _vote_threshold(threshold, majority if tested_total else 0, tested_total)
        status_class = {'meets': 'success', 'partial': 'warning', 'below': 'danger'}[flag_status]
        display = f'{count}/{tested_total} authorities can reach IPv6'
    else:
        label = title = note = flag_value = flag_threshold = ''
        flag_status = flag_text = ''
        status_class, display, tested_total, not_tested = 'muted', 'N/A', 0, []
    return {
        'state': state,
        'reachable_count': count,
        'tested_total': tested_total,
        'not_tested': not_tested,
        'display': display,
        'label': label,
        'title': title,
        'note': note,
        'css_class': _IPV6_CSS[status_class],
        'status_class': status_class,
        'visible': kind in ('fraction', 'not_tested', 'none', 'unreachable'),
        'show_ipv6': kind in ('fraction', 'not_tested'),
        'show_fraction': kind == 'fraction',
        'show_row': kind in ('fraction', 'not_tested', 'unreachable'),
        'flag_value': flag_value,
        'flag_status': flag_status,
        'flag_status_text': flag_text,
        'flag_threshold': flag_threshold,
    }


def _ipv6_vote_cell(vote: dict, show_ipv6: bool) -> str:
    """One authority's v6 cell: yes, no, not_tested, or absent.

    ``tests_ipv6 is False`` is set only when the fetcher saw that this authority's
    vote contains no ``a`` line. A missing flag is a legacy row and stays blank.
    """
    if vote.get('ipv6_reachable') is True:
        return 'yes'
    if not show_ipv6 or not vote.get('voted'):
        return 'absent'
    if vote.get('ipv6_reachable') is False:
        return 'no'
    if vote.get('tests_ipv6') is False:
        return 'not_tested'
    return 'absent'


def _format_reachability_summary(consensus_data: dict, ipv6: dict = None) -> dict:
    """Format reachability summary. ``ipv6`` is the shared classification when already computed."""
    reachability = consensus_data.get('reachability') or {}
    if not isinstance(reachability, dict):
        reachability = {}
    
    ipv4_count = _as_count(reachability.get('ipv4_reachable_count'))
    stored_total = reachability.get('total_authorities')
    if not isinstance(stored_total, int) or stored_total <= 0:
        stored_total = consensus_data.get('total_authorities')
    total, majority = resolve_voting_total(stored_total)
    if ipv6 is None:
        ipv6 = _classify_ipv6_reachability(reachability, total)
    # Copy the name list. The classification dict is also stored on the relay,
    # and a later append must not change both.
    summary = dict(ipv6)
    summary['not_tested'] = list(ipv6.get('not_tested') or [])
    summary['total'] = ipv6['tested_total']
    summary['authorities'] = _name_list(reachability.get('ipv6_reachable_authorities'))
    return {
        'ipv4': {
            'reachable_count': ipv4_count,
            'total': total,
            'display': f"{ipv4_count}/{total} authorities can reach IPv4",
            'status_class': 'success' if ipv4_count >= majority else 'danger',
            'authorities': reachability.get('ipv4_reachable_authorities', []),
        },
        'ipv6': summary,
    }


def _format_bandwidth_summary(consensus_data: dict, use_bits: bool = False) -> dict:
    """Format bandwidth summary."""
    bandwidth = consensus_data.get('bandwidth', {})
    
    median = bandwidth.get('median')  # Consensus weight, bytes/s (CollectorFetcher._format_bandwidth)
    avg = bandwidth.get('average')
    min_bw = bandwidth.get('min')
    max_bw = bandwidth.get('max')
    deviation = bandwidth.get('deviation')
    
    # Pre-compute median display components for template efficiency
    median_display = _format_bandwidth_value(median, use_bits)
    median_int = None
    median_unit = None
    if median_display and median_display != 'N/A':
        parts = median_display.split(' ', 1)
        if len(parts) == 2:
            try:
                median_int = int(float(parts[0]))
                median_unit = parts[1]
            except (ValueError, TypeError):
                pass
    
    # Pre-compute BW authority color coding for template efficiency
    bw_auth_measured = bandwidth.get('bw_auth_measured_count', 0)
    bw_auth_total = bandwidth.get('bw_auth_total', 0)
    bw_auth_majority = (bw_auth_total // 2) + 1 if bw_auth_total > 0 else 0
    
    # Color logic: green for majority, yellow for 3 to <majority, red for 0-2
    if bw_auth_measured >= bw_auth_majority:
        bw_auth_color = '#28a745'  # green
    elif bw_auth_measured >= 3:
        bw_auth_color = '#856404'  # yellow
    else:
        bw_auth_color = '#dc3545'  # red
    
    return {
        'median': median,
        'median_display': median_display,
        'median_int': median_int,      # Pre-computed integer for template
        'median_unit': median_unit,    # Pre-computed unit for template
        'average': avg,
        'average_display': _format_bandwidth_value(avg, use_bits),
        'min': min_bw,
        'min_display': _format_bandwidth_value(min_bw, use_bits),
        'max': max_bw,
        'max_display': _format_bandwidth_value(max_bw, use_bits),
        'deviation': deviation,
        'deviation_display': _format_bandwidth_value(deviation, use_bits),
        'measurement_count': bandwidth.get('measurement_count', 0),
        'unmeasured': bandwidth.get('unmeasured', False),
        'deviation_class': 'warning' if deviation and median and deviation > median * 0.5 else 'normal',
        # BW authority measurement data with pre-computed values
        'bw_auth_measured_count': bw_auth_measured,
        'bw_auth_total': bw_auth_total,
        'bw_auth_majority': bw_auth_majority,  # Pre-computed for template
        'bw_auth_color': bw_auth_color,        # Pre-computed for template
        'bw_auth_not_measured_names': bandwidth.get('bw_auth_not_measured_names', []),
    }


def _identify_issues(consensus_data: dict, current_flags: list = None, observed_bandwidth: int = 0, version: str = None, recommended_version: bool = None) -> List[dict]:
    """
    Identify issues that may affect relay status.
    
    BACKWARD COMPATIBILITY: This function is kept for existing callers and tests.
    Implementation has been moved to relay_diagnostics.generate_issues_from_consensus().
    
    Note: This wrapper maintains the original behavior. The new implementation in
    relay_diagnostics.py has updated severity levels (6 issues changed from 'info' 
    to 'warning'), but this wrapper preserves the original severities for backward
    compatibility with existing tests.
    
    Based on Tor dir-spec (https://spec.torproject.org/dir-spec/) and
    common issues from tor-relays mailing list.
    
    Args:
        consensus_data: Raw consensus evaluation data
        current_flags: Relay's current flags (from Onionoo)
        observed_bandwidth: Relay's observed bandwidth for Guard eligibility
        version: Tor version string running on the relay
        recommended_version: Whether the version is recommended
    
    Returns:
        List of issue dicts with: severity, category, title, description, suggestion
    """
    if _generate_issues_impl is not None:
        return _generate_issues_impl(
            consensus_data, current_flags, observed_bandwidth,
            version, recommended_version
        )
    # Fallback: import here only if module-level import failed
    from ..relay_diagnostics import generate_issues_from_consensus
    return generate_issues_from_consensus(
        consensus_data, current_flags, observed_bandwidth,
        version, recommended_version
    )


def _format_thresholds_table(flag_thresholds: Dict[str, dict]) -> dict:
    """Format flag thresholds into comparison table."""
    if not flag_thresholds:
        return {'available': False}
    
    # Collect all threshold keys
    all_keys = set()
    for thresholds in flag_thresholds.values():
        all_keys.update(thresholds.keys())
    
    # Sort keys for consistent display
    sorted_keys = sorted(all_keys)
    
    # Build table rows
    rows = []
    for key in sorted_keys:
        row = {
            'threshold_name': key,
            'display_name': _format_threshold_name(key),
            'values': {},
        }
        for auth_name, thresholds in sorted(flag_thresholds.items()):
            value = thresholds.get(key)
            row['values'][auth_name] = {
                'raw': value,
                'display': _format_threshold_value(key, value),
            }
        rows.append(row)
    
    return {
        'available': True,
        'authorities': sorted(flag_thresholds.keys()),
        'rows': rows,
    }


def _format_threshold_name(key: str) -> str:
    """Format threshold key for display."""
    display_names = {
        'stable-uptime': 'Stable Uptime',
        'stable-mtbf': 'Stable MTBF',
        'fast-speed': 'Fast Speed',
        'guard-wfu': 'Guard WFU',
        'guard-tk': 'Guard Time Known',
        'guard-bw-inc-exits': 'Guard BW (inc. exits)',
        'guard-bw-exc-exits': 'Guard BW (exc. exits)',
        'hsdir-wfu': 'HSDir WFU',
        'hsdir-tk': 'HSDir Time Known',
        'enough-mtbf': 'Enough MTBF',
    }
    return display_names.get(key, key.replace('-', ' ').title())


def _format_threshold_value(key: str, value: Any) -> str:
    """Format threshold value for display. Uses shared helper functions."""
    if value is None:
        return 'N/A'
    
    # Format time values (in seconds) using _format_days helper
    if 'uptime' in key or 'tk' in key or 'mtbf' in key:
        days = value / SECONDS_PER_DAY
        if days >= 1:
            return _format_days(value, suffix=' days')
        hours = value / 3600
        return f"{hours:.1f} hours"
    
    # Format WFU (fraction to percentage) using shared formatter
    if 'wfu' in key:
        if isinstance(value, float) and value <= 1:
            return _format_wfu_display(value)
        return f"{value}%"
    
    # Format bandwidth values using shared formatter
    if 'bw' in key or 'speed' in key:
        return _format_bandwidth_value(value)
    
    return str(value)


def _format_bandwidth_value(value: Any, use_bits: bool = False) -> str:
    """
    Format bandwidth value for display.
    Leverages existing BandwidthFormatter for KB/s and above.
    Handles sub-KB values directly (BandwidthFormatter doesn't support B/s).
    
    Args:
        value: Bandwidth in bytes/second
        use_bits: If True, display in bits (Mbit/s), otherwise bytes (MB/s)
    """
    if value is None:
        return 'N/A'
    
    # Handle sub-KB values directly (BandwidthFormatter starts at KB/s)
    if value < 1000:
        if use_bits:
            return f"{value * 8} bit/s"
        return f"{value} B/s"
    
    # Use shared cached formatter for this use_bits setting
    if _get_bw_formatter is not None:
        formatter = _get_bw_formatter(use_bits=use_bits)
        try:
            return formatter.format_bandwidth_with_suffix(value, decimal_places=1)
        except (ValueError, TypeError):
            pass
    
    # Manual fallback if BandwidthFormatter not available
    if use_bits:
        value_bits = value * 8
        if value_bits >= 1000000000:
            return f"{value_bits / 1000000000:.1f} Gbit/s"
        elif value_bits >= 1000000:
            return f"{value_bits / 1000000:.1f} Mbit/s"
        else:
            return f"{value_bits / 1000:.1f} Kbit/s"
    else:
        if value >= 1000000000:
            return f"{value / 1000000000:.1f} GB/s"
        elif value >= 1000000:
            return f"{value / 1000000:.1f} MB/s"
        else:
            return f"{value / 1000:.1f} KB/s"


def _get_latency_class(latency_ms: Optional[float]) -> str:
    """Get CSS class for latency value."""
    if latency_ms is None:
        return 'muted'
    if latency_ms < 200:
        return 'success'
    elif latency_ms < 500:
        return 'warning'
    else:
        return 'danger'
