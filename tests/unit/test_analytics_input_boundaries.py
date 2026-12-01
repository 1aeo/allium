"""Malformed optional API fields must not poison unrelated analytics or stop a build."""

import math
import os
import time

import pytest

from allium.lib.exit_dns_health import (
    attach_exit_dns_health_to_relays,
    build_exit_dns_health_map,
    calculate_exit_dns_health_metrics,
)
from allium.lib.first_seen_correction import correct_first_seen
from allium.lib.prometheus_metrics import generate_prometheus_metrics
from allium.lib.statistical_utils import StatisticalUtils
from allium.lib.contact_sorting import parse_epoch, sort_contact_relays
from allium.lib.bandwidth_utils import (
    _calculate_bandwidth_stability,
    _calculate_peak_performance,
    calculate_bandwidth_reliability_metrics,
    calculate_relay_bandwidth_average,
    calculate_total_data_from_history,
    process_all_bandwidth_data_consolidated,
)
from allium.lib.aroi_validation import _format_timestamp, calculate_aroi_validation_metrics
from allium.lib.exit_dns_health import _parse_resolver
from allium.lib.page_writer import ENV
from allium.lib.time_utils import format_timestamp, format_timestamp_ago
from allium.lib.uptime_utils import _compute_uptime_percentage_and_datapoints
from tests.unit.prometheus_fixtures import make_relay_set, sample_dns_metadata


@pytest.mark.parametrize('bad_timing', ['bad', True, -1, float('nan'), float('inf')])
def test_invalid_dns_latency_does_not_poison_other_exit_percentiles(bad_timing):
    data = {'results': [
        {'exit_fingerprint': 'GOOD', 'status': 'success', 'timing': {'total_ms': 100}},
        {'exit_fingerprint': 'BAD', 'status': 'success', 'timing': {'total_ms': bad_timing}},
    ]}
    health_map = build_exit_dns_health_map(data)
    relays = [{'fingerprint': fp, 'flags': ['Exit']} for fp in ('GOOD', 'BAD')]
    attach_exit_dns_health_to_relays(relays, health_map)
    assert relays[0]['exit_dns_health_timing_ms'] == 100
    assert relays[0]['exit_dns_health_timing_percentile'] == 0
    assert relays[1]['exit_dns_health_status'] == 'success'
    assert relays[1]['exit_dns_health_timing_ms'] is None
    assert relays[1]['exit_dns_health_timing_percentile'] is None


@pytest.mark.parametrize('bad_timing', [None, ['bad'], 'bad', 5])
def test_malformed_dns_timing_object_is_unavailable(bad_timing):
    health_map = build_exit_dns_health_map({'results': [
        {'exit_fingerprint': 'GOOD', 'status': 'success', 'timing': bad_timing},
    ]})
    assert health_map['GOOD']['timing_ms'] is None


@pytest.mark.parametrize('metadata', [None, [], 'bad'])
def test_malformed_dns_metadata_is_unavailable(metadata):
    metrics = calculate_exit_dns_health_metrics({'metadata': metadata})
    assert metrics['exit_dns_health_available'] is False


@pytest.mark.parametrize('bad_value', [None, 'bad', True, float('nan'), float('inf')])
def test_invalid_dns_counts_and_latency_do_not_abort_dashboard_or_metrics(tmp_path, bad_value):
    data = sample_dns_metadata()
    data['metadata'].update(tested_relays=bad_value, dns_fail=bad_value, timing={'total': None})
    metrics = calculate_exit_dns_health_metrics(data)
    assert metrics['exit_dns_health_tested'] == 0
    assert metrics['exit_dns_health_fail'] == 0
    assert metrics['exit_dns_health_timing_avg_ms'] == 0
    generate_prometheus_metrics(make_relay_set([], exit_dns_health_data=data), str(tmp_path))
    text = (tmp_path / 'metrics').read_text()
    assert 'aeo1_exit_dns_success_ratio 0\n' in text
    assert '# EOF' in text


@pytest.mark.parametrize('timestamp', ['nan', 'inf', float('nan'), float('inf'), 10 ** 400])
def test_nonfinite_scan_timestamp_does_not_abort_metrics(tmp_path, timestamp):
    data = sample_dns_metadata()
    data['metadata']['timestamp'] = timestamp
    generate_prometheus_metrics(make_relay_set([], exit_dns_health_data=data), str(tmp_path))
    assert 'aeo1_exit_scan_timestamp_seconds 0\n' in (tmp_path / 'metrics').read_text()


@pytest.mark.parametrize('factor', ['bad', True, -1, float('nan'), float('inf'), 10 ** 400, 0.5, 2 / 999])
def test_invalid_uptime_factor_cannot_report_nonfinite_or_impossible_uptime(factor):
    value, count = _compute_uptime_percentage_and_datapoints([999] * 40, factor)
    assert math.isfinite(value) and value == 0.0
    assert count == 40


def test_boolean_uptime_slots_do_not_satisfy_minimum_sample_count():
    assert _compute_uptime_percentage_and_datapoints([999] * 29 + [True]) == (0.0, 29)


@pytest.mark.parametrize('bad_slot', ['bad', True, -1, float('nan'), float('inf'), {}])
def test_malformed_uptime_slot_cannot_move_first_seen_earlier(bad_slot):
    relay = {'fingerprint': 'FP', 'first_seen': '2026-01-01 00:00:00'}
    details = {'relays': [relay]}
    uptime = {'relays': [{'fingerprint': 'FP', 'uptime': {'5_years': {
        'first': '2020-01-01 00:00:00', 'interval': 864000, 'values': [bad_slot],
    }}}]}
    correct_first_seen(details, uptime)
    assert relay['first_seen'] == '2026-01-01 00:00:00'
    assert details['_first_seen_correction_summary']['no_signal'] == 1


def test_singleton_percentiles_and_documented_endpoints():
    assert StatisticalUtils.calculate_percentiles([42], [0, 50, 100]) == {
        '0th': 42, '50th': 42, '100th': 42,
    }
    assert StatisticalUtils.calculate_percentiles([0, 100], [0, 100]) == {'0th': 0, '100th': 100}


def test_fractional_percentiles_follow_linear_interpolation():
    assert StatisticalUtils.calculate_percentiles([0, 100], [2.5, 25.0]) == {'2.5th': 2.5, '25.0th': 25.0}


@pytest.mark.parametrize('fingerprint', [['FP'], {'fp': 'FP'}, 123])
def test_malformed_details_fingerprint_cannot_abort_first_seen_repair(fingerprint):
    data = {'relays': [{'fingerprint': fingerprint, 'first_seen': '2026-01-01 00:00:00'}]}
    correct_first_seen(data, {'relays': [{'fingerprint': 'FP', 'uptime': {}}]})
    assert data['_first_seen_correction_summary']['missing_uptime'] == 1


@pytest.mark.skipif(not hasattr(time, 'tzset'), reason='requires process timezone control')
def test_contact_timestamp_order_is_utc_across_a_local_dst_gap():
    saved_tz = os.environ.get('TZ')
    relays = [
        {'fingerprint': 'EARLY', 'first_seen': '2026-03-08 02:30:00'},
        {'fingerprint': 'LATE', 'first_seen': '2026-03-08 03:00:00'},
    ]
    try:
        for zone in ('UTC', 'America/Los_Angeles'):
            os.environ['TZ'] = zone
            time.tzset()
            assert [r['fingerprint'] for r in sort_contact_relays(relays, 'first_seen')] == ['LATE', 'EARLY']
            assert parse_epoch('1970-01-01 00:00:00') == 0
    finally:
        if saved_tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = saved_tz
        time.tzset()


def test_malformed_optional_first_hop_does_not_hide_dns_status():
    health_map = build_exit_dns_health_map({'results': [
        {'exit_fingerprint': 'GOOD', 'status': 'success', 'first_hop': ['bad']},
    ]})
    relays = [{'fingerprint': 'GOOD', 'flags': ['Exit']}]
    attach_exit_dns_health_to_relays(relays, health_map)
    assert relays[0]['exit_dns_health_status'] == 'success'
    assert relays[0]['exit_dns_health_first_hop'] is None


def test_zero_historical_peak_is_unavailable_instead_of_dividing_by_zero():
    members = [{'fingerprint': 'FP'}]
    history = {'FP': {'read_history': {'1_year': {'factor': 1, 'values': [0, 0]}}}}
    assert _calculate_peak_performance(members, history, '6_months', 10) == (None, None)


@pytest.mark.parametrize('interval', [True, 0.5, 1.5])
def test_noninteger_uptime_interval_is_not_first_seen_evidence(interval):
    relay = {'fingerprint': 'FP', 'first_seen': '2026-01-01 00:00:00'}
    data = {'relays': [relay]}
    correct_first_seen(data, {'relays': [{'fingerprint': 'FP', 'uptime': {'1_month': {
        'first': '2020-01-01 00:00:00', 'interval': interval, 'values': [999],
    }}}]})
    assert relay['first_seen'] == '2026-01-01 00:00:00'
    assert data['_first_seen_correction_summary']['no_signal'] == 1


@pytest.mark.parametrize('count', [None, 'bad', True, -1, float('nan'), float('inf')])
def test_bad_dns_failure_count_can_render_the_existing_template_condition(count):
    health_map = build_exit_dns_health_map({'results': [
        {'exit_fingerprint': 'FP', 'status': 'timeout', 'consecutive_failures': count},
    ]})
    relay = {'fingerprint': 'FP', 'flags': ['Exit']}
    attach_exit_dns_health_to_relays([relay], health_map)
    template = ENV.from_string('{% if relay.exit_dns_health_consecutive_failures > 1 %}repeated{% endif %}')
    assert template.render(relay=relay) == ''
    assert relay['exit_dns_health_consecutive_failures'] == 0


@pytest.mark.parametrize('instances', [None, ['bad'], {'probe': 'bad'}, {'probe': {'timing': {'total_ms': 'bad'}}}])
def test_bad_dns_cross_validation_details_do_not_break_timing_render(instances):
    health_map = build_exit_dns_health_map({'results': [
        {'exit_fingerprint': 'FP', 'status': 'timeout', 'cv': {'per_instance': instances}},
    ]})
    relay = {'fingerprint': 'FP', 'flags': ['Exit']}
    attach_exit_dns_health_to_relays([relay], health_map)
    template = ENV.from_string(
        '{% for name, row in relay.exit_dns_health_cv_per_instance.items() %}'
        '{% if row.timing %}{{ row.timing.total_ms / 1000 }}{% endif %}{% endfor %}')
    assert template.render(relay=relay) == ''


@pytest.mark.parametrize('proof_types', [None, ['bad'], {'dns_rsa': None},
                                       {'dns_rsa': {'total': None, 'valid': 'bad', 'success_rate': float('inf')}}])
def test_bad_aroi_proof_statistics_do_not_abort_valid_relay_classification(proof_types):
    relays = [{'fingerprint': 'F' * 40, 'contact': 'operator@example.org', 'flags': []}]
    data = {'metadata': {}, 'statistics': {'proof_types': proof_types},
            'results': [{'fingerprint': 'F' * 40, 'valid': False}]}
    metrics = calculate_aroi_validation_metrics(relays, data)
    assert metrics['dns_rsa_total'] == metrics['dns_rsa_valid'] == metrics['dns_rsa_success_rate'] == 0
    assert metrics['aroi_unvalidated_count'] == 1


@pytest.mark.parametrize('factor', [True, 'bad', float('nan'), float('inf')])
def test_bad_peak_history_factors_do_not_emit_nonfinite_capacity(factor):
    history = {'FP': {'read_history': {'1_year': {'factor': factor, 'values': [1, 2]}}}}
    assert _calculate_peak_performance([{'fingerprint': 'FP'}], history, '6_months', 10) == (None, None)


@pytest.mark.parametrize('mean', [1, 10])
def test_finite_peak_inputs_cannot_emit_infinite_derived_metrics(mean):
    history = {'FP': {'read_history': {'1_year': {'factor': 1e-308, 'values': [1]}}}}
    assert _calculate_peak_performance([{'fingerprint': 'FP'}], history, '6_months', mean) == (None, None)


@pytest.mark.parametrize('stat', ['ciissversion_declared', 'ciissversion_validated', 'v3_failure_categories'])
@pytest.mark.parametrize('value', [['bad'], {'3': None}, {'3': 'bad'}])
def test_bad_aroi_count_maps_do_not_escape_into_templates(stat, value):
    data = {'metadata': {'success_rate': None}, 'statistics': {stat: value},
            'results': [{'fingerprint': 'F' * 40, 'valid': False}]}
    metrics = calculate_aroi_validation_metrics(
        [{'fingerprint': 'F' * 40, 'contact': 'operator@example.org', 'flags': []}], data)
    assert metrics[stat] == ({'3': 0} if isinstance(value, dict) else {})
    assert metrics['aroi_validation_success_rate'] == 0


def test_bandwidth_reliability_default_formatter_keeps_mean_separate_from_deviation():
    metrics = calculate_bandwidth_reliability_metrics(
        [{'fingerprint': 'FP'}], {'relays': [{'fingerprint': 'FP'}]}, '1_month', 1000, 100)
    stability = metrics['bandwidth_stability']
    assert stability['mean_formatted'] == 1000
    assert stability['std_dev_formatted'] == 100
    assert stability['mean_unit'] == stability['std_dev_unit'] == 'bytes/s'


def test_bandwidth_utils_malformed_and_overflow_inputs():
    assert calculate_total_data_from_history(None)['1_month'] == 0
    assert calculate_total_data_from_history({
        '1_month': {'factor': 1e308, 'interval': 100, 'values': [1e308, 1]},
        '6_months': {'factor': True, 'interval': 86400, 'values': [10]},
    }) == {'1_month': 0, '6_months': 0, '1_year': 0, '5_years': 0}

    assert calculate_relay_bandwidth_average([100] * 35 + [True, float('nan')]) == 100.0
    assert calculate_relay_bandwidth_average([1e308, 1e308] + [10] * 30) == 0.0
    assert _calculate_bandwidth_stability(float('inf'), 1.0, None, None) is None
    assert _calculate_bandwidth_stability(1.0, float('nan'), None, None) is None

    metrics = calculate_bandwidth_reliability_metrics(
        [{'fingerprint': 'FP'}], None, '6_months', 1000, 100,
        bandwidth_map={'FP': {'read_history': {'6_months': {
            'first': '1969-10-03 12:00:00',
            'last': '1969-12-31 12:00:00',
            'interval': 86400,
            'factor': 1.0,
            'values': [10] * 90,
        }}}},
    )
    assert metrics['bandwidth_stability'] is not None
    assert metrics['growth_trend'] is not None

    consolidated = process_all_bandwidth_data_consolidated(
        [{'fingerprint': 'FP', 'flags': None}],
        {'relays': [{'fingerprint': 'FP', 'read_history': {'6_months': {'factor': 1.0, 'values': ['bad', float('nan')]}}}]},
    )
    assert consolidated['relay_bandwidth_data']['FP']['bandwidth_averages']['6_months'] == 0.0


def test_statistical_utils_bounds_and_constant_outliers():
    assert StatisticalUtils.calculate_percentile([10, 20, 30], -5) == 10
    assert StatisticalUtils.calculate_percentile([10, 20, 30], 150) == 30
    assert StatisticalUtils.calculate_percentiles([10, 20, 30], [-1, 0, True, 50, 100, 150]) == {
        '-1th': 10, '0th': 10, 'Trueth': pytest.approx(10.2), '50th': 20, '100th': 30, '150th': 30,
    }
    outliers = StatisticalUtils.calculate_outliers([5.0, 5.0, 5.0], {'A': {'value': 10.0}})
    assert outliers == {'low_outliers': [], 'high_outliers': []}


def test_exit_dns_and_time_boundaries():
    parsed = _parse_resolver({'queries': {'unknown_a': 1e308, 'unknown_b': 1e308, 'cloudflare': 5}})
    assert parsed['queries'] == {'other': 1e308, 'cloudflare': 5.0}
    assert build_exit_dns_health_map({'results': 'invalid'}) == {}

    relays = [{'fingerprint': None, 'flags': None}, {'fingerprint': 'EXIT1', 'flags': ['Exit']}]
    attach_exit_dns_health_to_relays(relays, {})
    assert relays[0]['exit_dns_health_status'] is None
    assert relays[1]['exit_dns_health_status'] == 'untested'

    for bad_ts in (True, float('nan'), float('inf'), 10 ** 400):
        assert format_timestamp(bad_ts) == 'N/A'
        assert format_timestamp_ago(bad_ts) == 'N/A'
    assert format_timestamp(10 ** 20) == 'N/A'
    assert format_timestamp_ago(10 ** 20) == 'in the future'

    assert _format_timestamp(12345) == 'Unknown'
    assert _format_timestamp('2026-05-01T14:30:00+02:00') == '2026-05-01 12:30 UTC'
    assert _format_timestamp('9999-12-31T23:30:00-01:00') == '9999-12-31T23:30:00-01:00'
