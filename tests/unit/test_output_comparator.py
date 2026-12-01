"""The output gate must detect changed bytes and fail closed on read errors."""

import os
import subprocess
import sys
from unittest.mock import patch

import pytest

import compare_outputs as comparator


@pytest.mark.parametrize('populated', [None, 'before', 'after'])
def test_empty_output_cannot_pass(tmp_path, monkeypatch, capsys, populated):
    before, after = tmp_path / 'before', tmp_path / 'after'
    before.mkdir()
    after.mkdir()
    if populated:
        (tmp_path / populated / 'index.html').write_text('generated', encoding='utf-8')
    monkeypatch.setattr('sys.argv', ['compare_outputs.py', '--baseline', str(before), '--after', str(after)])
    with pytest.raises(SystemExit) as exited:
        comparator.main()
    assert exited.value.code == 2
    report = capsys.readouterr().out
    assert 'contains no files' in report
    assert 'PASS' not in report


def test_unreadable_subdirectory_cannot_be_silently_omitted(tmp_path, monkeypatch, capsys):
    (tmp_path / 'index.html').write_text('generated', encoding='utf-8')

    def walk(path, **kwargs):
        yield str(path), ['relay'], ['index.html']
        error = PermissionError(13, 'Permission denied', str(tmp_path / 'relay'))
        if kwargs.get('onerror'):
            kwargs['onerror'](error)

    monkeypatch.setattr(comparator.os, 'walk', walk)
    monkeypatch.setattr('sys.argv', ['compare_outputs.py', '--baseline', str(tmp_path), '--after', str(tmp_path)])
    with pytest.raises(SystemExit) as exited:
        comparator.main()
    assert exited.value.code == 2
    report = capsys.readouterr().out
    assert 'could not inventory' in report
    assert 'relay' in report
    assert 'PASS' not in report


def test_nested_directory_links_cannot_hide_changed_content(tmp_path, monkeypatch, capsys):
    before, after = tmp_path / 'before', tmp_path / 'after'
    for root, body in ((before, 'old'), (after, 'new')):
        root.mkdir()
        (root / 'index.html').write_text('same', encoding='utf-8')
        target = tmp_path / (root.name + '-assets')
        target.mkdir()
        (target / 'style.css').write_text(body, encoding='utf-8')
        (root / 'assets').symlink_to(target, target_is_directory=True)
    monkeypatch.setattr('sys.argv', ['compare_outputs.py', '--baseline', str(before), '--after', str(after)])
    with pytest.raises(SystemExit) as exited:
        comparator.main()
    assert exited.value.code == 2
    assert 'directory symlink' in capsys.readouterr().out


def test_explicit_symlinked_root_can_be_inventoried(tmp_path):
    target = tmp_path / 'target'
    target.mkdir()
    (target / 'index.html').write_text('same', encoding='utf-8')
    link = tmp_path / 'site'
    link.symlink_to(target, target_is_directory=True)
    assert set(comparator.get_files(link)) == {'index.html'}


def test_parent_swapped_after_inventory_cannot_expose_outside_content(tmp_path, capsys):
    root = tmp_path / 'site'
    (root / 'relay').mkdir(parents=True)
    inside = root / 'relay' / 'index.html'
    inside.write_text('generated', encoding='utf-8')
    inventory = comparator.get_files(root)
    (root / 'relay').rename(root / 'original-relay')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'index.html').write_text('private outside content', encoding='utf-8')
    (root / 'relay').symlink_to(outside, target_is_directory=True)

    assert comparator.classify_file(('relay/index.html', inside, inside, root, root))[0] == 'error'
    comparator.show_diffs(['relay/index.html'], inventory, inventory, 20, root, root)
    report = capsys.readouterr().out
    assert 'ERROR' in report
    assert 'private outside content' not in report


def test_regular_file_symlink_is_rejected_during_inventory(tmp_path):
    target = tmp_path / 'outside.html'
    target.write_text('outside content', encoding='utf-8')
    output = tmp_path / 'output'
    output.mkdir()
    (output / 'index.html').symlink_to(target)
    with pytest.raises(OSError, match='non-regular'):
        comparator.get_files(output)


def test_file_swapped_for_symlink_after_inventory_is_not_read(tmp_path):
    output = tmp_path / 'output'
    output.mkdir()
    path = output / 'index.html'
    path.write_text('generated', encoding='utf-8')
    inventory = comparator.get_files(output)
    target = tmp_path / 'outside.html'
    target.write_text('outside content', encoding='utf-8')
    path.unlink()
    path.symlink_to(target)
    assert comparator.classify_file(('index.html', inventory['index.html'], target))[0] == 'error'


def test_symlink_swap_is_rejected_without_o_nofollow(tmp_path, monkeypatch):
    path = tmp_path / 'index.html'
    path.write_text('generated', encoding='utf-8')
    target = tmp_path / 'outside.html'
    target.write_text('outside content', encoding='utf-8')
    original_open = os.open

    def swap_before_open(name, flags, *args, **kwargs):
        path.unlink()
        path.symlink_to(target)
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.delattr(comparator.os, 'O_NOFOLLOW', raising=False)
    monkeypatch.setattr(comparator.os, 'open', swap_before_open)
    assert comparator.classify_file(('index.html', path, target))[0] == 'error'


def test_regular_hard_links_remain_comparable(tmp_path):
    target = tmp_path / 'chart.png'
    target.write_bytes(b'chart bytes')
    linked = tmp_path / 'linked.png'
    os.link(target, linked)
    assert set(comparator.get_files(tmp_path)) == {'chart.png', 'linked.png'}
    assert comparator.classify_file(('chart.png', target, linked))[0] == 'identical'


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='requires named pipes')
def test_fifo_is_rejected_during_inventory(tmp_path):
    os.mkfifo(tmp_path / 'blocked')
    with pytest.raises(OSError, match='non-regular'):
        comparator.get_files(tmp_path)


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='requires named pipes')
def test_worker_cannot_block_on_a_fifo(tmp_path):
    fifo = tmp_path / 'blocked'
    os.mkfifo(fifo)
    result = subprocess.run([
        sys.executable, '-c',
        'import sys; import compare_outputs as c; print(c.classify_file(("asset", sys.argv[1], sys.argv[1]))[0])',
        str(fifo),
    ], cwd=os.path.dirname(comparator.__file__), capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'error'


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


@pytest.mark.parametrize('before, after', [
    ('<p>UP 97%</p>', '<p>UP 12%</p>'),
    ('<a href="relay/abc12d3a/">relay</a>', '<a href="relay/abc98d3a/">relay</a>'),
    ('Generated by <a href="https://good.example">allium</a>',
     'Generated by <a href="https://wrong.example">allium</a>'),
    ('<p>Last updated: unavailable</p>', '<p>Last updated: corrupt</p>'),
    ('<img src="bandwidth-1m.svg">', '<img src="bandwidth-6m.svg">'),
    ('<a href="#1m">View</a>', '<a href="#6m">View</a>'),
    ('<div id="1m">same</div>', '<div id="6m">same</div>'),
])
def test_timestamp_normalization_does_not_hide_content_regressions(tmp_path, before, after):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text(before, encoding='utf-8')
    candidate.write_text(after, encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'content_diff'


def test_elapsed_time_text_is_still_timestamp_only(tmp_path):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text('<p>1y 2mo 3d ago</p>', encoding='utf-8')
    candidate.write_text('<p>1y 2mo 4d ago</p>', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'timestamp_only'


@pytest.mark.parametrize('before,after', [
    ('5 days ago', '6 days ago'),
    ('3w 2d 5h 17m ago', '3w 2d 5h 18m ago'),
    ('1y 2mo 3w 4d 5h ago', '1y 2mo 3w 4d 6h ago'),
])
def test_supported_elapsed_units_remain_timestamp_only(tmp_path, before, after):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text(before, encoding='utf-8')
    candidate.write_text(after, encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'timestamp_only'


def test_long_non_duration_text_finishes_within_bounded_time(tmp_path):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text('1m ' * 25000, encoding='utf-8')
    candidate.write_text('2m ' * 25000, encoding='utf-8')
    result = subprocess.run([
        sys.executable, '-c',
        'import sys; import compare_outputs as c; print(c.classify_file(("index.html", sys.argv[1], sys.argv[2]))[0])',
        str(baseline), str(candidate),
    ], cwd=os.path.dirname(comparator.__file__), capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'content_diff'


@pytest.mark.parametrize('prefix', ['', 'Last fetch was at '])
@pytest.mark.parametrize('zone', ['GMT', 'UTC'])
def test_rfc_timestamps_accept_known_producer_zones(tmp_path, prefix, zone):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text(f'{prefix}Fri, 27 Feb 2026 09:08:02 {zone}.', encoding='utf-8')
    candidate.write_text(f'{prefix}Fri, 27 Feb 2026 09:09:03 {zone}.', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'timestamp_only'


@pytest.mark.parametrize('prefix', ['', 'Last fetch was at '])
@pytest.mark.parametrize('zone', ['GMT', 'UTC'])
def test_rfc_timezone_suffix_cannot_hide_content(tmp_path, prefix, zone):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text(f'{prefix}Fri, 27 Feb 2026 09:08:02 {zone}', encoding='utf-8')
    candidate.write_text(f'{prefix}Fri, 27 Feb 2026 09:08:02 {zone}_onclick_alert', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'content_diff'


@pytest.mark.parametrize('status, expected', [('healthy', 'timestamp_only'), ('unavailable', 'content_diff')])
def test_validation_minute_timestamps_preserve_surrounding_content(tmp_path, status, expected):
    baseline, candidate = tmp_path / 'before.html', tmp_path / 'after.html'
    baseline.write_text('Validation data last updated: 2026-11-29 12:00 UTC; healthy', encoding='utf-8')
    candidate.write_text(f'Validation data last updated: 2026-11-29 12:05 UTC; {status}', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == expected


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


@pytest.mark.parametrize('before, after', [
    ('<td>2026-11-30 12:00:00</td>', '<td></td>'),
    ('<td></td>', '<td>2026-11-30 12:00:00</td>'),
    ('<td>2026-11-30 12:00:00</td><td></td>', '<td></td><td>2026-11-30 12:00:00</td>'),
    ('<p>[VOLATILE]</p>', '<p>2026-11-30 12:00:00</p>'),
])
def test_deleted_added_or_shifted_timestamps_are_content_diff(tmp_path, before, after):
    assert comparator.VOLATILE_RE.groups == 0
    baseline = tmp_path / 'before.html'
    candidate = tmp_path / 'after.html'
    baseline.write_text(before, encoding='utf-8')
    candidate.write_text(after, encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'content_diff'


def test_updated_timestamps_at_same_positions_remain_timestamp_only(tmp_path):
    baseline = tmp_path / 'before.html'
    candidate = tmp_path / 'after.html'
    baseline.write_text('<td>59s ago</td><td>2026-11-30 12:00:00</td>', encoding='utf-8')
    candidate.write_text('<td>1m 0s ago</td><td>2026-11-30 12:05:00</td>', encoding='utf-8')
    assert comparator.classify_file(('index.html', baseline, candidate))[0] == 'timestamp_only'


def test_nested_directory_junction_cannot_escape_inventory(tmp_path, monkeypatch):
    root = tmp_path / 'site'
    assets = root / 'assets'
    assets.mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    real_realpath = os.path.realpath

    def fake_realpath(path):
        if os.fspath(path) == str(assets):
            return str(outside)
        return real_realpath(path)

    monkeypatch.setattr(comparator.os.path, 'realpath', fake_realpath)
    with pytest.raises(OSError, match='directory symlink'):
        comparator.get_files(root)
