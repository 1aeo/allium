"""Malformed history must remain gaps, and calendar dates must order runs."""

from datetime import date, datetime, timedelta, timezone
import math

import pytest

from allium.lib import pressure_history as pressure
from allium.lib.charts.pressure import directory_chart


@pytest.mark.parametrize('text', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_nonfinite_directory_csv_rows_are_missing(text):
    parsed = pressure.parse_dirbytes(
        'date,dirread,dirwrite\n2026-11-01,0,12.5\n2026-11-02,0,%s\n' % text)
    assert parsed == {date(2026, 11, 1): 12.5}


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), True, 10 ** 400, 'bad'])
def test_corrupt_cached_readings_do_not_poison_charts_or_baseline(value):
    document = pressure.empty_document()
    for offset in range(20):
        day = date(2026, 11, 1) + timedelta(days=offset)
        document['days'][day.isoformat()] = {'directory': 20.0}
    document['days']['2026-11-20']['directory'] = value

    assert pressure.latest_value(document, 'directory') == (date(2026, 11, 19), 20.0)
    _, readings = pressure.series_window(document, 'directory', datetime(2026, 11, 20, tzinfo=timezone.utc), '1m')
    assert readings[-1] is None
    assert pressure.percentile([10, value, 20], 0.5) == 15
    chart = directory_chart(document, '1m')
    assert chart is not None
    assert all(reading is None or math.isfinite(reading) for reading in readings)


def test_nonfinite_observations_do_not_freeze_a_broken_band():
    document = pressure.empty_document()
    for offset in range(pressure.MIN_BAND):
        day = pressure.BASELINE_START + timedelta(days=offset)
        document['days'][day.isoformat()] = {'directory': float('inf')}
    pressure.freeze_bands(document)
    assert 'directory' not in document['bands']


def test_unpadded_dates_use_calendar_order_for_latest_and_status():
    document = pressure.empty_document()
    document['days'] = {
        '2026-11-9': {'overload_share': 2.0, 'overload_publishers': 100, 'guard': 900, 'flags_ok': True},
        '2026-11-10': {'overload_share': 12.0, 'overload_publishers': 100, 'guard': 800, 'flags_ok': True},
    }
    assert pressure.latest_value(document, 'overload_share') == (date(2026, 11, 10), 12.0)
    assert pressure.status_since(document, 5.0) == ('high', date(2026, 11, 10), 12.0)
    assert pressure.guard_below_since(document, 1000) == (date(2026, 11, 9), 1)
    _, readings = pressure.series_window(document, 'guard', date(2026, 11, 10), '1m', flags=True)
    assert readings[-2:] == [900, 800]


def test_canonical_day_wins_over_alias_in_all_history_views():
    document = pressure.empty_document()
    document['days'] = {
        '2026-11-9': {'guard': 100, 'flags_ok': True},
        '2026-11-09': {'guard': 999, 'flags_ok': True},
    }
    day = date(2026, 11, 9)
    assert pressure.latest_value(document, 'guard', flags=True) == (day, 999)
    assert pressure.series_latest(document)[1]['guard'] == (day, 999)
    assert pressure.series_window(document, 'guard', day, '1m', flags=True)[1][-1] == 999


def test_unpadded_dates_cannot_bridge_a_missing_day():
    document = pressure.empty_document()
    document['days'] = {
        '2026-11-9': {'guard': 900, 'flags_ok': True},
        '2026-11-11': {'guard': 800, 'flags_ok': True},
    }
    assert pressure.guard_below_since(document, 1000) == (date(2026, 11, 11), 0)


@pytest.mark.parametrize('row', ['bad', [1, 2], 1])
def test_corrupt_cached_day_is_a_gap_and_can_be_refreshed(row):
    document = pressure.empty_document()
    document['days']['2026-11-01'] = row
    _, readings = pressure.series_window(document, 'directory', date(2026, 11, 1), '1m')
    assert readings[-1] is None
    pressure.apply_dirbytes(document, {date(2026, 11, 1): 12.5})
    assert document['days']['2026-11-01']['directory'] == 12.5


def test_corrupt_cached_day_can_receive_descriptor_data():
    document = pressure.empty_document()
    document['days']['2026-11-01'] = 'bad'
    pressure.apply_overload_maps(document, [{date(2026, 11, 1): {'A' * 40: True}}],
                                 datetime(2026, 11, 10, tzinfo=timezone.utc))
    assert document['days']['2026-11-01']['overload_share'] == 100.0
