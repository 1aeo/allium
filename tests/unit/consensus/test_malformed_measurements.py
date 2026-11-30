"""Malformed external values must not abort an otherwise usable consensus view."""

import pytest

from allium.lib.consensus.collector_fetcher import document_time, format_scanner_measurements


@pytest.mark.parametrize('rtt', [float('inf'), 10 ** 1000], ids=['infinite', 'overflowing_integer'])
def test_unrepresentable_rtt_does_not_discard_scanner_row(rtt):
    result = format_scanner_measurements({'scanners': [{'scanner': 'test', 'bw': 100, 'rtt': rtt}]})
    assert result['rows'][0]['bw_display'] == '100.0 KB/s'
    assert result['rows'][0]['rtt_value'] is None
    assert result['rows'][0]['rtt_display'] == '—'
    assert result['any_rtt'] is False


@pytest.mark.parametrize('timestamp', ['0001-01-01T00:00:00+14:00', '9999-12-31T23:59:59-14:00'])
def test_unrepresentable_utc_vote_time_falls_back_to_valid_published(timestamp):
    assert document_time({'valid_after': timestamp, 'published': '2026-11-30 00:00:00'}) == '2026-11-30 00:00:00'
