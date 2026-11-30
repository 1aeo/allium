"""Cache failures must not discard valid source data or block the next fetch."""

import json
import urllib.error
from dataclasses import replace
from unittest.mock import Mock

import pytest

from allium.lib import workers


ONIONOO = {'relays_published': '2026-11-30 00:00:00', 'relays': []}


def _fetch_with_snapshot(monkeypatch, config, response, cached=None, cache_age=60, **kwargs):
    """Provide one HTTP response and a cache without doing network or disk I/O."""
    fetch = Mock(return_value=json.dumps(response).encode())
    save = Mock(return_value=True)
    monkeypatch.setattr(workers, '_fetch_url_with_total_timeout', fetch)
    monkeypatch.setattr(workers, '_save_cache', save)
    monkeypatch.setattr(workers, '_load_cache', Mock(return_value=cached))
    monkeypatch.setattr(workers._cache_manager, 'get_cache_age', lambda name: cache_age if cached is not None else None)
    result = workers._fetch_with_cache_fallback('https://example.invalid/data', config, **kwargs)
    return result, fetch, save


@pytest.mark.parametrize('cache_age', [60, -3600])
def test_zero_cache_hours_forces_bandwidth_refresh(monkeypatch, cache_age):
    config = replace(workers.BANDWIDTH_CONFIG, retry_count=0)
    newer = dict(ONIONOO, relays_published='2026-11-30 01:00:00')
    result, fetch, _ = _fetch_with_snapshot(
        monkeypatch, config, newer, ONIONOO, cache_age=cache_age, cache_hours_override=0, return_fresh_cache=True)
    assert result == newer
    assert fetch.call_args.args[1] == config.timeout_stale_cache


@pytest.mark.parametrize('response', [
    None, [], {'error': 'temporarily unavailable'}, {'relays': None},
    dict(ONIONOO, relays=[None]), dict(ONIONOO, relays=['not a relay']),
])
def test_invalid_onionoo_response_preserves_usable_cache(monkeypatch, response):
    config = replace(workers.DETAILS_CONFIG, retry_count=0)
    result, _, save = _fetch_with_snapshot(monkeypatch, config, response, ONIONOO)
    assert result == ONIONOO
    save.assert_not_called()


@pytest.mark.parametrize('fingerprint', [None, [], {}, False, 42, '', '   '])
def test_invalid_relay_identity_cannot_replace_a_good_cache(monkeypatch, fingerprint):
    response = dict(ONIONOO, relays=[{'fingerprint': fingerprint}])
    result, _, save = _fetch_with_snapshot(
        monkeypatch, replace(workers.DETAILS_CONFIG, retry_count=0), response, ONIONOO)
    assert result == ONIONOO
    save.assert_not_called()


@pytest.mark.parametrize('config,validator,response', [
    (workers.AROI_CONFIG, workers._validate_aroi_response,
     {'metadata': {}, 'statistics': {}, 'results': []}),
    (workers.EXIT_DNS_HEALTH_CONFIG, workers._validate_exit_dns_health_response,
     {'metadata': {'timestamp': '2026-11-30T00:00:00Z', 'dns_success_rate_percent': 100}, 'results': []}),
])
def test_response_validator_also_rejects_invalid_fresh_cache(monkeypatch, config, validator, response):
    result, fetch, _ = _fetch_with_snapshot(
        monkeypatch, replace(config, retry_count=0), response, {'results': 'corrupt'},
        return_fresh_cache=True, validator=validator)
    assert result == response
    assert fetch.call_count == 1


def test_orphaned_timestamp_does_not_send_conditional_request(monkeypatch):
    monkeypatch.setattr(workers, '_read_timestamp', lambda name: 'Mon, 30 Nov 2026 00:00:00 GMT')
    result, fetch, _ = _fetch_with_snapshot(monkeypatch, workers.DETAILS_CONFIG, ONIONOO)
    assert result == ONIONOO
    assert 'If-Modified-Since' not in (fetch.call_args.args[2] or {})


def test_bad_response_preserves_cache_and_next_not_modified_still_works(monkeypatch):
    """A temporary JSON error response must not destroy the cached Onionoo document."""
    name = workers.DETAILS_CONFIG.api_name
    stamp = 'Mon, 30 Nov 2026 00:00:00 GMT'
    assert workers._save_cache(name, ONIONOO)
    workers._write_timestamp(name, stamp)
    path = workers._cache_manager.get_file_path(name + '.json')
    original = path.read_bytes()
    fetch = Mock(side_effect=[
        b'{"error":"temporarily unavailable"}',
        urllib.error.HTTPError('https://example.invalid/data', 304, 'Not Modified', {}, None),
    ])
    monkeypatch.setattr(workers, '_fetch_url_with_total_timeout', fetch)

    for _ in range(2):
        assert workers.fetch_onionoo_details('https://example.invalid/data', lambda message: None) == ONIONOO
        assert path.read_bytes() == original
        assert workers._read_timestamp(name) == stamp
    assert fetch.call_count == 2
    assert all(call.args[2]['If-Modified-Since'] == stamp for call in fetch.call_args_list)


@pytest.mark.parametrize('document', [None, [], {'workers': None}, {'workers': []}, {'workers': 'invalid'}])
def test_malformed_state_does_not_poison_worker_updates(monkeypatch, tmp_path, document):
    state_file = tmp_path / 'state.json'
    state_file.write_text(json.dumps(document))
    monkeypatch.setattr(workers, 'STATE_FILE', str(state_file))
    monkeypatch.setattr(workers, '_worker_status', {'previous_run': {'status': 'ready'}})
    workers._load_state()
    assert workers.get_all_worker_status() == {}
    workers._mark_ready('onionoo_details')
    assert workers.get_worker_status('onionoo_details')['status'] == 'ready'


def test_malformed_worker_records_do_not_reach_diagnostics(monkeypatch, tmp_path):
    state_file = tmp_path / 'state.json'
    valid = {'status': 'ready', 'timestamp': 100, 'error': None}
    state_file.write_text(json.dumps({'workers': {'valid': valid, 'invalid': None}}))
    monkeypatch.setattr(workers, 'STATE_FILE', str(state_file))
    workers._load_state()
    assert workers.get_all_worker_status() == {'valid': valid}


@pytest.mark.parametrize('field,value', [
    ('metadata', None), ('statistics', []), ('results', {}),
    ('results', [None]), ('results', [{'valid': 'false'}]),
    ('results', [{'valid': 1}]), ('results', [{'valid': None}]),
])
def test_aroi_validator_rejects_malformed_fields_and_nonboolean_verdicts(field, value):
    document = {'metadata': {}, 'statistics': {}, 'results': [{'valid': False}]}
    document[field] = value
    assert workers._validate_aroi_response(document) is False


def test_aroi_validator_preserves_missing_and_boolean_verdicts():
    assert workers._validate_aroi_response({
        'metadata': {}, 'statistics': {}, 'results': [{}, {'valid': False}, {'valid': True}],
    }) is True
