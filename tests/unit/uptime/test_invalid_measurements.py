"""Invalid scaling metadata is not evidence of measured low or zero uptime."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from allium.lib.aroileaders import _calculate_reliability_score
from allium.lib.relays import Relays
from allium.lib.uptime_utils import (
    DEFAULT_UPTIME_FACTOR,
    _compute_uptime_percentage_and_datapoints,
    calculate_network_uptime_percentiles,
    extract_relay_uptime_for_period,
)

PERIOD = '6_months'


def _entry(fingerprint, factor=DEFAULT_UPTIME_FACTOR, samples=40, value=999):
    return {'fingerprint': fingerprint, 'uptime': {PERIOD: {'factor': factor, 'values': [value] * samples}}}


@pytest.mark.parametrize('factor', [float('nan'), float('inf'), -1, True, 'bad', 0.5, 1e308])
@pytest.mark.parametrize('samples', [20, 40])
def test_measurement_failure_reason_is_separate_from_raw_sample_count(factor, samples):
    data = {'relays': [_entry(f'GOOD{i}') for i in range(10)] + [_entry('BAD', factor, samples)]}
    # Too few samples cannot establish an out-of-range derived percentage;
    # intrinsically invalid metadata must still be identified at either count.
    expected = 'insufficient_data' if samples < 30 and factor in (0.5, 1e308) else 'invalid_data'
    value, count = _compute_uptime_percentage_and_datapoints([999] * samples, factor)
    assert value == 0 and count == samples  # Backward-compatible count remains truthful.
    result = calculate_network_uptime_percentiles(data, PERIOD)
    excluded = result['filtering_stats']['excluded']
    assert excluded[expected] == 1
    assert excluded['low_uptime'] == 0
    assert excluded['insufficient_data' if expected == 'invalid_data' else 'invalid_data'] == 0
    assert result['total_relays'] == 10


def test_valid_zero_and_insufficient_histories_keep_their_existing_classification():
    data = {'relays': [_entry(f'GOOD{i}') for i in range(10)] + [
        _entry('ZERO', 0), _entry('SPARSE', samples=20),
    ]}
    result = calculate_network_uptime_percentiles(data, PERIOD)
    assert result['filtering_stats']['excluded'] == {
        'no_uptime_data': 0, 'insufficient_data': 1, 'low_uptime': 1, 'invalid_data': 0,
    }


def _operator():
    relays = [{'fingerprint': fp, 'nickname': fp, 'flags': ['Running']} for fp in ('GOOD', 'ZERO', 'BAD')]
    data = {'relays': [_entry('GOOD'), _entry('ZERO', 0), _entry('BAD', float('nan'))]}
    return relays, data


def test_raw_operator_average_keeps_true_zero_and_excludes_invalid_metadata():
    relays, data = _operator()
    result = extract_relay_uptime_for_period(relays, data, PERIOD)
    assert result['valid_relays'] == 2
    assert result['uptime_values'] == [100.0, 0.0]
    assert 'BAD' not in result['relay_breakdown']


def test_precomputed_operator_path_preserves_raw_counts_and_clears_recovered_invalid_status():
    relays, data = _operator()
    relay_set = SimpleNamespace(
        json={'relays': relays}, uptime_data=data, progress_logger=Mock(),
        _apply_statistical_coloring=Mock(), _process_flag_uptime_display=Mock(),
        _basic_uptime_processing=Mock(side_effect=AssertionError('unexpected fallback')),
    )
    Relays._reprocess_uptime_data(relay_set)
    bad = relays[-1]
    assert bad['_uptime_datapoints'][PERIOD] == 40
    assert bad['_invalid_uptime_periods'] == {PERIOD: 'invalid_data'}
    assert '_invalid_uptime_periods' not in relays[0]
    result = _calculate_reliability_score(relays, data, PERIOD)
    assert result['valid_relays'] == 2
    assert result['average_uptime'] == 50.0
    assert 'BAD' not in result['breakdown']

    data['relays'][-1]['uptime'][PERIOD]['factor'] = DEFAULT_UPTIME_FACTOR
    Relays._reprocess_uptime_data(relay_set)
    assert bad['_uptime_datapoints'][PERIOD] == 40
    assert '_invalid_uptime_periods' not in bad
    assert _calculate_reliability_score(relays, data, PERIOD)['valid_relays'] == 3
