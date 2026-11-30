"""The output gate must detect changed bytes and fail closed on read errors."""

from unittest.mock import patch

import pytest

import compare_outputs as comparator


@pytest.mark.parametrize('suffix', ['.png', '.svg', '.woff', '.json', '.html', ''])
def test_equal_size_different_bytes_are_not_identical(tmp_path, suffix):
    baseline = tmp_path / ('before' + suffix)
    after = tmp_path / ('after' + suffix)
    baseline.write_bytes(b'old\xff')
    after.write_bytes(b'new\xfe')
    assert comparator.classify_file((after.name, baseline, after))[0] == 'content_diff'


@pytest.mark.parametrize('suffix', ['.png', '.html', ''])
def test_identical_bytes_need_no_decoding(tmp_path, suffix):
    path = tmp_path / ('asset' + suffix)
    path.write_bytes(b'\xff\xfe')
    assert comparator.classify_file((path.name, path, path))[0] == 'identical'


def test_timestamp_only_html_still_passes(tmp_path):
    baseline = tmp_path / 'before.html'
    after = tmp_path / 'after.html'
    baseline.write_text('<p>2026-11-29 12:00:00</p>\n', encoding='utf-8')
    after.write_text('<p>2026-11-29 12:05:00</p>\n', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, after))[0] == 'timestamp_only'


@pytest.mark.parametrize('after_bytes', [b'<p>same</p>', b'<p>same</p>\r\n'])
def test_html_line_endings_are_content(tmp_path, after_bytes):
    baseline = tmp_path / 'before.html'
    after = tmp_path / 'after.html'
    baseline.write_bytes(b'<p>same</p>\n')
    after.write_bytes(after_bytes)
    assert comparator.classify_file(('index.html', baseline, after))[0] == 'content_diff'


def test_read_error_fails_report_and_command(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'index.html'
    path.write_text('same', encoding='utf-8')
    with patch('builtins.open', side_effect=PermissionError('denied')):
        assert comparator.classify_file(('index.html', path, path))[0] == 'error'

    # A read failure is delivered by a worker even when both inventories match.
    class ErrorPool:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def map(self, function, items, **kwargs):
            return [('error', item[0]) for item in items]

    monkeypatch.setattr(comparator, 'ProcessPoolExecutor', ErrorPool)
    monkeypatch.setattr('sys.argv', [
        'compare_outputs.py', '--baseline', str(tmp_path), '--after', str(tmp_path), '--quiet',
    ])
    with pytest.raises(SystemExit) as exited:
        comparator.main()
    assert exited.value.code == 1
    report = capsys.readouterr().out
    assert 'REVIEW NEEDED - 1' in report
    assert 'PASS' not in report
