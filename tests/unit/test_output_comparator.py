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


@pytest.mark.parametrize('after_bytes, ending', [
    (b'<p>same</p>', 'no final newline'),
    (b'<p>same</p>\r\n', 'CRLF'),
])
def test_html_line_endings_are_content(tmp_path, capsys, after_bytes, ending):
    baseline = tmp_path / 'before.html'
    after = tmp_path / 'after.html'
    baseline.write_bytes(b'<p>same</p>\n')
    after.write_bytes(after_bytes)
    assert comparator.classify_file(('index.html', baseline, after))[0] == 'content_diff'
    comparator.show_diffs(['index.html'], {'index.html': baseline}, {'index.html': after}, 20)
    report = capsys.readouterr().out
    assert '--- index.html ---' in report
    assert 'Line endings differ:' in report
    assert "'LF': 1" in report and f"'{ending}': 1" in report


@pytest.mark.parametrize('before, after', [
    (b'Validation data last updated: 2026-11-29 12:00:00\n',
     b'Validation data last updated: 2026-11-29 12:05:00\r\n'),
    (b'Last updated: 2026-11-29 12:00:00\n</p>\n',
     b'Last updated: 2026-11-29 12:05:00\n\n</p>\n'),
    (b'Validation data last updated: 2026-11-29 12:00:00\n<p>same</p>\r\n',
     b'Validation data last updated: 2026-11-29 12:05:00\r\n<p>same</p>\n'),
    ('Validation data last updated: 2026-11-29 12:00:00\u2028'.encode('utf-8'),
     b'Validation data last updated: 2026-11-29 12:05:00\n'),
])
def test_volatile_patterns_cannot_hide_line_ending_changes(tmp_path, capsys, before, after):
    baseline = tmp_path / 'before.html'
    candidate = tmp_path / 'after.html'
    baseline.write_bytes(before)
    candidate.write_bytes(after)
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'content_diff'
    comparator.show_diffs(['index.html'], {'index.html': baseline}, {'index.html': candidate}, 20)
    assert 'Line endings differ:' in capsys.readouterr().out


@pytest.mark.parametrize('suffix, payload, explanation', [
    ('.png', b'image bytes', 'Binary content differs'),
    ('.html', b'\xff', 'Non-UTF-8 content differs'),
    ('.bin', b'\x00\x1b', 'Binary control characters in content'),
])
def test_binary_differences_have_bounded_explanation(tmp_path, capsys, suffix, payload, explanation):
    baseline = tmp_path / ('before' + suffix)
    after = tmp_path / ('after' + suffix)
    baseline.write_bytes(b'old' + payload * 10000)
    after.write_bytes(b'new' + payload * 10000)
    name = 'asset' + suffix
    comparator.show_diffs([name], {name: baseline}, {name: after}, 20)
    report = capsys.readouterr().out
    assert f'--- {name} ---' in report
    assert explanation in report
    assert len(report) < 500
    assert '\x00' not in report and '\x1b' not in report


def test_direct_compare_text_does_not_hide_timestamp_differences(tmp_path, capsys):
    baseline = tmp_path / 'before.json'
    after = tmp_path / 'after.json'
    baseline.write_text('{"at":"2026-11-29 12:00:00"}', encoding='utf-8')
    after.write_text('{"at":"2026-11-29 12:05:00"}', encoding='utf-8')
    comparator.show_diffs(['index.json'], {'index.json': baseline}, {'index.json': after}, 20)
    report = capsys.readouterr().out
    assert '2026-11-29 12:00:00' in report and '2026-11-29 12:05:00' in report


def test_minified_diff_lines_are_bounded(tmp_path, capsys):
    baseline = tmp_path / 'before.json'
    after = tmp_path / 'after.json'
    baseline.write_text('{"data":"' + 'a' * 10000 + '"}', encoding='utf-8')
    after.write_text('{"data":"' + 'b' * 10000 + '"}', encoding='utf-8')
    comparator.show_diffs(['index.json'], {'index.json': baseline}, {'index.json': after}, 20)
    report = capsys.readouterr().out
    assert '[line truncated]' in report
    assert len(report) < 3000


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
    assert 'UNREADABLE FILES (1)' in report
    assert '  - index.html' in report
    assert 'PASS' not in report
