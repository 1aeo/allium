"""Finite source scalars must not produce infinite counts or impossible rates."""

import math

import pytest

from allium.lib.aroi_validation import calculate_aroi_validation_metrics


def _metrics(proof_types, fallback=73.5):
    return calculate_aroi_validation_metrics(
        [{'fingerprint': 'F' * 40, 'contact': 'operator@example.org', 'flags': []}],
        {'metadata': {'success_rate': fallback}, 'statistics': {'proof_types': proof_types},
         'results': [{'fingerprint': 'F' * 40, 'valid': False}]},
    )


@pytest.mark.parametrize('valid', [1e308, 50])
def test_overflowing_version_counts_are_unavailable_without_poisoning_other_version(valid):
    metrics = _metrics({
        'dns_rsa': {'total': 1e308, 'valid': valid},
        'uri_rsa': {'total': 1e308, 'valid': valid},
        'dns_familyid_ed25519': {'total': 20, 'valid': 10},
    })
    assert metrics['v2_total'] == metrics['v2_valid'] == metrics['v2_success_rate'] == 0
    assert (metrics['v3_total'], metrics['v3_valid'], metrics['v3_success_rate']) == (20, 10, 50)
    assert metrics['aroi_validation_success_rate'] == 73.5
    assert all(math.isfinite(value) for value in metrics.values() if isinstance(value, (int, float)))


def test_overflow_only_in_combined_versions_uses_metadata_fallback():
    metrics = _metrics({
        'dns_rsa': {'total': 1e308, 'valid': 1e308},
        'dns_familyid_ed25519': {'total': 1e308, 'valid': 5e307},
    })
    assert metrics['v2_total'] == metrics['v3_total'] == 1e308
    assert metrics['v2_success_rate'] == 100
    assert metrics['v3_success_rate'] == 50
    assert metrics['aroi_validation_success_rate'] == 73.5


def test_mixed_large_integer_and_float_counts_cannot_raise_during_sum():
    metrics = _metrics({
        'dns_rsa': {'total': 10 ** 308, 'valid': 10 ** 308},
        'uri_rsa': {'total': 10 ** 308, 'valid': 10 ** 308},
        'dns_familyid_ed25519': {'total': 0.0, 'valid': 0.0},
    })
    assert metrics['v2_total'] == metrics['v2_valid'] == 0
    assert metrics['aroi_validation_success_rate'] == 73.5


@pytest.mark.parametrize('fallback', [1e308, 101, -1, float('nan'), float('inf')])
def test_unusable_fallback_success_rate_never_escapes_its_percentage_range(fallback):
    metrics = _metrics({}, fallback)
    assert metrics['aroi_validation_success_rate'] == 0


def test_impossible_count_ratio_and_reported_rate_are_not_published():
    metrics = _metrics({'dns_rsa': {'total': 1, 'valid': 1e308, 'success_rate': 1e308}})
    assert (metrics['v2_total'], metrics['v2_valid'], metrics['v2_success_rate']) == (0, 0, 0)
    assert metrics['dns_rsa_success_rate'] == 0
    assert metrics['aroi_validation_success_rate'] == 73.5


@pytest.mark.parametrize('other_proof', ['uri_rsa', 'dns_familyid_ed25519'])
def test_invalid_component_cannot_borrow_another_proofs_denominator(other_proof):
    metrics = _metrics({
        'dns_rsa': {'total': 1, 'valid': 2},
        other_proof: {'total': 100, 'valid': 0},
    })
    assert (metrics['v2_total'], metrics['v2_valid'], metrics['v2_success_rate']) == (0, 0, 0)
    assert metrics['aroi_validation_success_rate'] == 73.5
    if other_proof == 'dns_familyid_ed25519':
        assert (metrics['v3_total'], metrics['v3_valid'], metrics['v3_success_rate']) == (100, 0, 0)


def test_finite_counts_keep_types_and_existing_arithmetic():
    metrics = _metrics({'dns_rsa': {'total': 4.0, 'valid': 3, 'success_rate': 75}})
    assert metrics['v2_total'] == 4.0 and type(metrics['v2_total']) is float
    assert metrics['v2_valid'] == 3 and type(metrics['v2_valid']) is int
    assert metrics['dns_rsa_success_rate'] == 75 and type(metrics['dns_rsa_success_rate']) is int
    assert metrics['v2_success_rate'] == metrics['aroi_validation_success_rate'] == 75.0
    large = _metrics({'dns_rsa': {'total': 5e307, 'valid': 2.5e307},
                      'uri_rsa': {'total': 5e307, 'valid': 2.5e307}})
    assert large['v2_total'] == 1e308
    assert large['v2_success_rate'] == large['aroi_validation_success_rate'] == 50.0
