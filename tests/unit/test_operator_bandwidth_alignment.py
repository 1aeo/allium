"""Operator histories combine UTC buckets, never unrelated array positions."""

from datetime import datetime, timedelta, timezone
import statistics

import pytest

from allium.lib.bandwidth_utils import (
    build_bandwidth_map,
    calculate_bandwidth_reliability_metrics,
    extract_operator_daily_bandwidth_totals,
)

DAY = 86400


def _block(first, values, interval=DAY, factor=1):
    start = datetime.strptime(first, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    return {
        'first': first,
        'last': (start + timedelta(seconds=interval * (len(values) - 1))).strftime('%Y-%m-%d %H:%M:%S'),
        'interval': interval, 'factor': factor, 'values': values,
    }


def _data(blocks, published='2026-06-04 12:00:00', period='6_months'):
    return {'relays_published': published, 'relays': [
        {'fingerprint': fp, 'read_history': {period: block}}
        for fp, block in blocks.items()
    ]}


def _totals(data, period='6_months'):
    members = [{'fingerprint': row['fingerprint']} for row in data['relays']]
    return extract_operator_daily_bandwidth_totals(members, data, period)


def test_different_start_dates_sum_only_simultaneous_samples():
    data = _data({'A': _block('2026-06-01 12:00:00', [10, 10]),
                  'B': _block('2026-06-02 12:00:00', [20, 20])})
    assert _totals(data) == {'daily_totals': [10, 30, 20], 'average_daily_total': 20, 'valid_days': 3}


def test_nulls_are_missing_measurements_and_do_not_shift_later_dates():
    data = _data({'A': _block('2026-06-01 12:00:00', [10, None, 30]),
                  'B': _block('2026-06-02 12:00:00', [20, None])})
    assert _totals(data)['daily_totals'] == [10, 20, 30]
    only_a = _data({'A': _block('2026-06-01 12:00:00', [10, None, 30])})
    assert _totals(only_a) == {'daily_totals': [10, 30], 'average_daily_total': 20, 'valid_days': 2}


def test_document_publication_does_not_trim_supplied_observations():
    data = _data({'OLD': _block('2025-12-30 12:00:00', [999, 999, 10, 20]),
                  'FUTURE': _block('2026-07-01 12:00:00', [999, 999])},
                 published='2026-07-01 12:00:00')
    assert _totals(data)['daily_totals'] == [999, 999, 10, 20, 999, 999]


def test_already_aligned_stale_history_keeps_all_its_observations():
    data = _data({'A': _block('2024-02-28 12:00:00', [999, 10, 20])},
                 published='2024-03-31 12:00:00', period='1_month')
    assert _totals(data, '1_month') == {'daily_totals': [999, 10, 20], 'average_daily_total': 343, 'valid_days': 3}


@pytest.mark.parametrize('bad', [
    _block('2026-06-01 06:00:00', [100, 100], interval=DAY // 2),
    dict(_block('2026-06-01 12:00:00', [100, 100]), last='2026-06-03 12:00:00'),
    _block('2026-06-01 13:00:00', [100, 100]),
])
def test_incompatible_or_inconsistent_buckets_cannot_pollute_valid_history(bad):
    data = _data({'BAD': bad, 'GOOD': _block('2026-06-01 12:00:00', [10, 20])})
    assert _totals(data)['daily_totals'] == [10, 20]


@pytest.mark.parametrize('missing', ['first', 'last', 'interval', 'factor'])
def test_missing_required_metadata_does_not_fall_back_to_array_index(missing):
    bad = _block('2026-06-01 12:00:00', [100, 100])
    del bad[missing]
    data = _data({'BAD': bad, 'GOOD': _block('2026-06-01 12:00:00', [10, 20])})
    assert _totals(data)['daily_totals'] == [10, 20]


def test_already_aligned_valid_data_keeps_exact_floating_addition_order():
    rows = [[1, 2, 3], [99, 88, 77], [333, 444, 555]]
    factors = [0.1, 0.17, 0.29]
    data = _data({str(i): _block('2026-06-01 12:00:00', row, factor=factor)
                  for i, (row, factor) in enumerate(zip(rows, factors))})
    # Original implementation adds in member order, without Python 3.12's
    # improved floating-point sum(), so retain that exact arithmetic contract.
    expected = [0, 0, 0]
    for i in range(3):
        for row, factor in zip(rows, factors):
            expected[i] += row[i] * factor
    assert _totals(data) == {
        'daily_totals': expected, 'average_daily_total': statistics.mean(expected), 'valid_days': 3,
    }


def test_zero_factor_retains_the_existing_no_bandwidth_result():
    data = _data({'A': _block('2026-06-01 12:00:00', [0, 0], factor=0)})
    assert _totals(data) == {'daily_totals': [], 'average_daily_total': 0.0, 'valid_days': 0}


def test_map_only_and_document_calls_use_the_same_provided_observations():
    data = _data({'A': _block('2026-06-01 12:00:00', [10, 10]),
                  'B': _block('2026-06-02 12:00:00', [20, 20])})
    members = [{'fingerprint': row['fingerprint']} for row in data['relays']]
    assert extract_operator_daily_bandwidth_totals(members, None, '6_months', build_bandwidth_map(data)) == _totals(data)


@pytest.mark.parametrize('values', [[None, None], [float('nan'), float('inf')], [True, 1000]])
def test_empty_or_unusable_future_block_cannot_hide_good_observations(values):
    data = _data({'GOOD': _block('2026-06-01 12:00:00', [10, 20]),
                  'BAD': _block('2099-06-01 12:00:00', values)})
    members = [{'fingerprint': row['fingerprint']} for row in data['relays']]
    totals = extract_operator_daily_bandwidth_totals(members, None, '6_months', build_bandwidth_map(data))
    assert totals['daily_totals'] == [10, 20]


@pytest.mark.parametrize('values, published, recent, older', [
    ([10] * 30 + [15] * 30 + [20] * 30, '2026-06-30 12:00:00',
     'May 31 - Jun 29, 2026', 'Apr 01 - Apr 30, 2026'),
    ([10] * 20 + [None] * 10 + [10] * 10 + [15] * 30 + [20] * 30, '2026-07-10 12:00:00',
     'Jun 10 - Jul 09, 2026', 'Apr 01 - May 10, 2026'),
])
def test_growth_labels_use_the_observations_actually_compared(values, published, recent, older):
    data = _data({'A': _block('2026-04-01 12:00:00', values)}, published=published)
    metrics = calculate_bandwidth_reliability_metrics(
        [{'fingerprint': 'A'}], data, '6_months', 15, 1)
    growth = metrics['growth_trend']
    assert growth['growth_rate'] == 100
    assert f'most recent ({recent})' in growth['display']
    assert f'least recent ({older})' in growth['display']


def test_growth_and_public_average_use_the_same_untrimmed_observations():
    data = _data({'A': _block('2026-01-01 12:00:00', [10] * 60 + [20] * 60 + [30] * 60)},
                 published='2026-08-01 12:00:00')
    members = [{'fingerprint': 'A'}]
    mapping = build_bandwidth_map(data)
    totals = extract_operator_daily_bandwidth_totals(members, data, '6_months', mapping)['daily_totals']
    assert len(totals) == 180  # January 1 through June 29, regardless of publication in August
    third = len(totals) // 3
    expected = ((statistics.mean(totals[-third:]) - statistics.mean(totals[:third]))
                / statistics.mean(totals[:third]) * 100)
    growth = calculate_bandwidth_reliability_metrics(
        members, data, '6_months', 20, 1, bandwidth_map=mapping)['growth_trend']
    assert growth['growth_rate'] == expected
    assert 'least recent (Jan 01 - Mar 01, 2026)' in growth['display']


@pytest.mark.parametrize('factor', [float('nan'), float('inf'), True, -1, 'bad'])
def test_unusable_factor_cannot_poison_aligned_sibling_history(factor):
    data = _data({'BAD': _block('2026-06-01 12:00:00', [999, 999], factor=factor),
                  'GOOD': _block('2026-06-01 12:00:00', [10, 20])})
    assert _totals(data)['daily_totals'] == [10, 20]


@pytest.mark.parametrize('period, interval, second_start', [
    ('1_year', 2 * DAY, '2026-06-03 00:00:00'),
    ('5_years', 10 * DAY, '2026-06-11 00:00:00'),
])
def test_longer_periods_align_native_buckets_without_expanding_into_days(period, interval, second_start):
    data = _data({'A': _block('2026-06-01 00:00:00', [10, 10], interval=interval),
                  'B': _block(second_start, [20, 20], interval=interval)}, period=period)
    assert _totals(data, period) == {'daily_totals': [10, 30, 20], 'average_daily_total': 20, 'valid_days': 3}


def test_wide_gaps_do_not_allocate_or_average_unobserved_dates():
    data = _data({'OLD': _block('2004-06-01 12:00:00', [10, 20]),
                  'NEW': _block('2099-06-01 12:00:00', [30, 40])})
    assert _totals(data) == {'daily_totals': [10, 20, 30, 40], 'average_daily_total': 25, 'valid_days': 4}
