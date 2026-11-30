"""Cached Onionoo documents are used only when they look like Onionoo responses.

A truncated or hand-edited cache file must be treated as missing. Freshly
downloaded responses are not passed through the same check.
"""

import json
import os
import time
import urllib.error
from unittest.mock import call, patch

import pytest

from allium.lib import workers

JUNK = {
    "relays": [{"fingerprint": "ABC123", "nickname": "TestRelay"}],
    "version": "test_version",
}
VALID = {"relays_published": "2026-10-12 14:00:00", "relays": []}
URL = "http://example.test/details"
REPLACEMENT_STAMP = "Tue, 13 Oct 2026 01:02:03 GMT"
INVALID_DOCUMENT_LOG = (
    "cache file exists but is not a valid onionoo details document, treating as no cache..."
)


def test_validate_onionoo_document_accepts_published_string_and_relays_list():
    assert workers._validate_onionoo_document(
        {"relays_published": "2026-10-12 14:00:00", "relays": []}) is True


def test_validate_onionoo_document_rejects_non_documents():
    assert workers._validate_onionoo_document(JUNK) is False
    assert workers._validate_onionoo_document([]) is False
    assert workers._validate_onionoo_document(None) is False
    assert workers._validate_onionoo_document({
        "relays_published": "2026-10-12 14:00:00",
        "relays": {"fingerprint": "ABC123"},
    }) is False
    assert workers._validate_onionoo_document(
        {"relays_published": "", "relays": []}) is False


def test_onionoo_configs_check_cached_documents():
    validator = workers._validate_onionoo_document
    assert workers.DETAILS_CONFIG.cache_validator is validator
    assert workers.UPTIME_CONFIG.cache_validator is validator
    assert workers.BANDWIDTH_CONFIG.cache_validator is validator
    assert workers.AROI_CONFIG.cache_validator is None


def test_timeout_with_invalid_details_cache_does_not_return_junk():
    workers._save_cache("onionoo_details", JUNK)
    logs = []
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      side_effect=workers.TotalTimeoutError("timeout")), \
         patch.object(workers.time, "sleep"):
        result = workers._fetch_with_cache_fallback(
            URL, workers.DETAILS_CONFIG, progress_logger=logs.append)

    assert result is None
    assert result != JUNK
    assert INVALID_DOCUMENT_LOG in logs


def test_timeout_with_valid_details_cache_returns_document():
    workers._save_cache("onionoo_details", VALID)
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      side_effect=workers.TotalTimeoutError("timeout")):
        result = workers._fetch_with_cache_fallback(
            URL, workers.DETAILS_CONFIG, progress_logger=lambda message: None)

    assert result == VALID


@pytest.mark.parametrize("config", [workers.DETAILS_CONFIG, workers.UPTIME_CONFIG, workers.BANDWIDTH_CONFIG])
@pytest.mark.parametrize("stale_cache", [False, True])
def test_304_with_invalid_cache_refetches_without_timestamp(config, stale_cache):
    workers._save_cache(config.api_name, JUNK)
    timestamp = "Mon, 12 Oct 2026 14:00:00 GMT"
    workers._write_timestamp(config.api_name, timestamp)
    cache_age = config.cache_max_age_hours * 3600 if stale_cache else 60
    logs = []
    with patch.object(workers._cache_manager, "get_cache_age", return_value=cache_age), \
         patch.object(workers, "_fetch_url_with_total_timeout", side_effect=[
             urllib.error.HTTPError(URL, 304, "", {}, None),
             json.dumps(VALID).encode("utf-8"),
         ]) as fetch:
        result = workers._fetch_with_cache_fallback(
            URL, config, progress_logger=logs.append)

    initial_timeout = config.timeout_stale_cache if stale_cache else config.timeout_fresh_cache
    assert fetch.call_args_list == [
        call(URL, initial_timeout, {"If-Modified-Since": timestamp}, response_headers={}),
        call(URL, config.timeout_stale_cache, None, response_headers={}),
    ]
    assert result == VALID
    assert workers._load_cache(config.api_name) == VALID
    assert workers.get_worker_status(config.api_name)["status"] == "ready"
    assert f"cache file exists but is not a valid {config.display_name} document, treating as no cache..." in logs


@pytest.mark.parametrize("config", [workers.DETAILS_CONFIG, workers.UPTIME_CONFIG, workers.BANDWIDTH_CONFIG])
def test_304_with_valid_cache_returns_document_without_refetching(config):
    workers._save_cache(config.api_name, VALID)
    timestamp = "Mon, 12 Oct 2026 14:00:00 GMT"
    workers._write_timestamp(config.api_name, timestamp)
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      side_effect=urllib.error.HTTPError(URL, 304, "", {}, None)) as fetch:
        result = workers._fetch_with_cache_fallback(URL, config)

    assert result == VALID
    fetch.assert_called_once_with(
        URL, config.timeout_fresh_cache, {"If-Modified-Since": timestamp},
        response_headers={})
    assert workers.get_worker_status(config.api_name)["status"] == "ready"


def test_304_with_invalid_cache_does_not_repeat_unconditional_refetch():
    workers._save_cache("onionoo_details", JUNK)
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      side_effect=urllib.error.HTTPError(URL, 304, "", {}, None)) as fetch:
        result = workers._fetch_with_cache_fallback(URL, workers.DETAILS_CONFIG)

    assert result is None
    assert fetch.call_count == 2
    assert workers.get_worker_status("onionoo_details")["status"] == "stale"


def test_unexpected_error_does_not_return_invalid_cache():
    """The generic error path used to read the cache without load_cached()."""
    workers._save_cache("onionoo_details", JUNK)
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      return_value=json.dumps(VALID).encode("utf-8")), \
         patch.object(workers, "_save_cache", side_effect=RuntimeError("boom")):
        result = workers._fetch_with_cache_fallback(
            URL, workers.DETAILS_CONFIG, progress_logger=lambda message: None)

    assert result is None


def test_unexpected_error_returns_valid_cache():
    workers._save_cache("onionoo_details", VALID)
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      return_value=json.dumps(VALID).encode("utf-8")), \
         patch.object(workers, "_save_cache", side_effect=RuntimeError("boom")):
        result = workers._fetch_with_cache_fallback(
            URL, workers.DETAILS_CONFIG, progress_logger=lambda message: None)

    assert result == VALID


def test_fresh_invalid_bandwidth_cache_is_fetched_unconditionally():
    """Bandwidth returns a fresh cache before requesting. Rejecting that file
    clears its age; the download must not still send If-Modified-Since, or a
    304 leaves bandwidth missing until the bad file ages out."""
    workers._save_cache("onionoo_bandwidth", JUNK)
    workers._write_timestamp("onionoo_bandwidth", "Mon, 12 Oct 2026 14:00:00 GMT")
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      return_value=json.dumps(VALID).encode("utf-8")) as fetch, \
         patch.object(workers.time, "strftime", return_value=REPLACEMENT_STAMP):
        result = workers.fetch_onionoo_bandwidth(
            URL, cache_hours=12, progress_logger=lambda message: None)

    assert fetch.call_args_list == [
        call(URL, workers.BANDWIDTH_CONFIG.timeout_stale_cache, None, response_headers={}),
    ]
    assert result == VALID
    assert workers._load_cache("onionoo_bandwidth") == VALID
    assert workers._read_timestamp("onionoo_bandwidth") == REPLACEMENT_STAMP
    assert workers.get_worker_status("onionoo_bandwidth")["status"] == "ready"


def test_fresh_invalid_bandwidth_cache_refetches_when_server_still_returns_304():
    """A 304 after the file was already rejected must not skip the refetch."""
    workers._save_cache("onionoo_bandwidth", JUNK)
    workers._write_timestamp("onionoo_bandwidth", "Mon, 12 Oct 2026 14:00:00 GMT")
    with patch.object(workers, "_fetch_url_with_total_timeout", side_effect=[
            urllib.error.HTTPError(URL, 304, "", {}, None),
            json.dumps(VALID).encode("utf-8"),
         ]) as fetch, \
         patch.object(workers.time, "strftime", return_value=REPLACEMENT_STAMP):
        result = workers.fetch_onionoo_bandwidth(
            URL, cache_hours=12, progress_logger=lambda message: None)

    timeout = workers.BANDWIDTH_CONFIG.timeout_stale_cache
    assert fetch.call_args_list == [
        call(URL, timeout, None, response_headers={}),
        call(URL, timeout, None, response_headers={}),
    ]
    assert result == VALID
    assert workers._load_cache("onionoo_bandwidth") == VALID
    assert workers._read_timestamp("onionoo_bandwidth") == REPLACEMENT_STAMP
    assert workers.get_worker_status("onionoo_bandwidth")["status"] == "ready"


def test_fresh_invalid_bandwidth_cache_second_304_is_not_success():
    """The retry is one shot and does not send If-Modified-Since. Another 304
    leaves the rejected file in place and does not mark the worker ready."""
    workers._save_cache("onionoo_bandwidth", JUNK)
    workers._write_timestamp("onionoo_bandwidth", "Mon, 12 Oct 2026 14:00:00 GMT")
    cache_path = workers._cache_manager.get_file_path("onionoo_bandwidth.json")
    rejected_mtime = time.time() - 3600
    os.utime(cache_path, (rejected_mtime, rejected_mtime))

    with patch.object(workers, "_fetch_url_with_total_timeout",
                      side_effect=urllib.error.HTTPError(URL, 304, "", {}, None)) as fetch:
        result = workers.fetch_onionoo_bandwidth(
            URL, cache_hours=12, progress_logger=lambda message: None)

    timeout = workers.BANDWIDTH_CONFIG.timeout_stale_cache
    assert fetch.call_args_list == [
        call(URL, timeout, None, response_headers={}),
        call(URL, timeout, None, response_headers={}),
    ]
    assert result is None
    assert workers._load_cache("onionoo_bandwidth") == JUNK
    assert workers.get_worker_status("onionoo_bandwidth")["status"] == "stale"
    # A 304 for a valid document refreshes the cache mtime. A rejected file
    # must not be touched that way: it was not confirmed current.
    assert workers.get_cache_age("onionoo_bandwidth") > 3000


def test_fresh_valid_bandwidth_cache_does_not_fetch():
    """A valid fresh bandwidth cache still returns before any HTTP request."""
    workers._save_cache("onionoo_bandwidth", VALID)
    workers._write_timestamp("onionoo_bandwidth", "Mon, 12 Oct 2026 14:00:00 GMT")
    with patch.object(workers, "_fetch_url_with_total_timeout") as fetch:
        result = workers.fetch_onionoo_bandwidth(
            URL, cache_hours=12, progress_logger=lambda message: None)

    fetch.assert_not_called()
    assert result == VALID
    assert workers._load_cache("onionoo_bandwidth") == VALID
    assert workers._read_timestamp("onionoo_bandwidth") == "Mon, 12 Oct 2026 14:00:00 GMT"
    assert workers.get_worker_status("onionoo_bandwidth")["status"] == "ready"


def test_invalid_fresh_download_is_rejected_before_caching():
    with patch.object(workers, "_fetch_url_with_total_timeout",
                      return_value=json.dumps(JUNK).encode("utf-8")):
        result = workers._fetch_with_cache_fallback(
            URL, workers.DETAILS_CONFIG, progress_logger=lambda message: None)

    assert result is None
    assert workers._load_cache('onionoo_details') is None
    assert workers.get_worker_status('onionoo_details')['status'] == 'stale'
