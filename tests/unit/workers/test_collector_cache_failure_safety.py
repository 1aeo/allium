"""Corrupt CollecTor caches must neither bypass validation nor prevent fetching."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from allium.lib import consensus, workers


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 30, 12, tzinfo=timezone.utc).astimezone(tz)


def _cache():
    return {'votes': {'authority': {}}, 'relay_index': {},
            'consensus_method_info': {'total_voters': 1},
            'fetched_at': datetime.now(timezone.utc).isoformat()}


@pytest.mark.parametrize('field,value', [
    ('votes', []), ('relay_index', []), ('consensus_method_info', None),
    ('consensus_method_info', {'total_voters': 'nine'}),
    ('fetched_at', ''), ('fetched_at', None),
])
def test_invalid_collector_cache_is_rejected_without_raising(field, value):
    cached = _cache()
    cached[field] = value
    assert workers._validate_collector_cache(cached) is False


@pytest.mark.parametrize('failure', [RuntimeError('network failed'), {'votes': {}, 'relay_index': {}}])
def test_corrupt_cache_is_not_returned_when_refresh_fails(monkeypatch, failure):
    cached = _cache()
    cached['votes'] = []
    monkeypatch.setattr(workers, '_load_cache', lambda name: cached)
    monkeypatch.setattr(workers._cache_manager, 'get_cache_age', lambda name: 7200)
    monkeypatch.setattr(consensus, 'is_consensus_evaluation_enabled', lambda: True)
    fetcher = Mock()
    if isinstance(failure, Exception):
        fetcher.fetch_all.side_effect = failure
    else:
        fetcher.fetch_all.return_value = failure
    monkeypatch.setattr(consensus, 'CollectorFetcher', Mock(return_value=fetcher))
    assert workers.fetch_collector_consensus_data(progress_logger=lambda message: None) is None
    assert workers.get_worker_status('collector_consensus')['status'] == 'stale'


def test_older_usable_cache_remains_available_during_outage(monkeypatch):
    cached = _cache()
    cached['fetched_at'] = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()
    monkeypatch.setattr(workers, '_load_cache', lambda name: cached)
    monkeypatch.setattr(workers._cache_manager, 'get_cache_age', lambda name: 4 * 3600)
    monkeypatch.setattr(consensus, 'is_consensus_evaluation_enabled', lambda: True)
    fetcher = Mock()
    fetcher.fetch_all.side_effect = RuntimeError('network failed')
    monkeypatch.setattr(consensus, 'CollectorFetcher', Mock(return_value=fetcher))
    assert workers.fetch_collector_consensus_data(progress_logger=lambda message: None) == cached


@pytest.mark.parametrize('seconds,valid', [(3599, True), (3600, True), (3601, False)])
def test_collector_future_clock_skew_boundary(monkeypatch, seconds, valid):
    monkeypatch.setattr(workers, 'datetime', _Clock)
    cached = _cache()
    cached['fetched_at'] = (_Clock.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
    assert workers._validate_collector_cache(cached) is valid


def test_future_dated_cache_is_not_an_outage_fallback(monkeypatch):
    monkeypatch.setattr(workers, 'datetime', _Clock)
    cached = _cache()
    cached['fetched_at'] = (_Clock.now(timezone.utc) + timedelta(seconds=3601)).isoformat()
    monkeypatch.setattr(workers, '_load_cache', lambda name: cached)
    monkeypatch.setattr(workers._cache_manager, 'get_cache_age', lambda name: 7200)
    monkeypatch.setattr(consensus, 'is_consensus_evaluation_enabled', lambda: True)
    fetcher = Mock()
    fetcher.fetch_all.side_effect = RuntimeError('network failed')
    monkeypatch.setattr(consensus, 'CollectorFetcher', Mock(return_value=fetcher))
    assert workers.fetch_collector_consensus_data(progress_logger=lambda message: None) is None
