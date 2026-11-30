"""Inconsistent counts are unavailable ratios, never impossible or clamped health."""

import math

import pytest

from allium.lib.exit_dns_health import calculate_exit_dns_health_metrics, normalize_dns_metadata
from allium.lib.prometheus_metrics import generate_prometheus_metrics
from tests.unit.prometheus_fixtures import make_relay_set, sample_dns_metadata


@pytest.mark.parametrize('tested,consensus,success,expected_success,expected_reachability', [
    (10, 100, 11, 0, 0.1),
    (101, 100, 50, 0.495, 0),
    (1, 1, 1e308, 0, 1.0),
    (1e308, 1, 1e308, 1.0, 0),
    (1e308, 1e308, 1e308, 1.0, 1.0),
    (0, 100, 0, 0, 0.0),
    (10, 0, 10, 1.0, 0),
])
def test_exported_ratios_reject_inconsistent_counts_without_rewriting_them(
        tmp_path, tested, consensus, success, expected_success, expected_reachability):
    data = sample_dns_metadata()
    data['metadata'].update(tested_relays=tested, consensus_relays=consensus, dns_success=success)
    generate_prometheus_metrics(make_relay_set([], exit_dns_health_data=data), str(tmp_path))
    lines = (tmp_path / 'metrics').read_text().splitlines()
    for name, expected in (('aeo1_exit_dns_success_ratio', expected_success),
                           ('aeo1_exit_reachability_ratio', expected_reachability)):
        value = float(next(line.split(' ', 1)[1] for line in lines if line.startswith(name + ' ')))
        assert math.isfinite(value) and 0 <= value <= 1
        assert value == expected
    normalized = normalize_dns_metadata(data['metadata'])
    for key, expected in (('tested_relays', tested), ('consensus_relays', consensus), ('dns_success', success)):
        assert normalized[key] == expected
        assert type(normalized[key]) is type(expected)


@pytest.mark.parametrize('percentage', [101, 1e308, float('nan'), float('inf'), -1])
def test_dashboard_rejects_impossible_reported_percentages(percentage):
    data = sample_dns_metadata()
    data['metadata'].update(dns_success_rate_percent=percentage, reachability_rate_percent=percentage)
    metrics = calculate_exit_dns_health_metrics(data)
    assert metrics['exit_dns_health_success_rate'] == 0.0
    assert metrics['exit_dns_health_reachability_rate'] == 0.0


@pytest.mark.parametrize('percentage', [0, 12.5, 99.999, 100])
def test_valid_reported_percentage_values_and_types_are_preserved(percentage):
    data = sample_dns_metadata()
    data['metadata'].update(dns_success_rate_percent=percentage, reachability_rate_percent=percentage)
    normalized = normalize_dns_metadata(data['metadata'])
    for key in ('dns_success_rate_percent', 'reachability_rate_percent'):
        assert normalized[key] == percentage
        assert type(normalized[key]) is type(percentage)
