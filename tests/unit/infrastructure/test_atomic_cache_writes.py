"""Atomic cache replacement must remain atomic when writers overlap or fail."""

import threading
import os
import errno
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from allium.lib import file_io_utils
from allium.lib.file_io_utils import CacheManager, atomic_file


def test_overlapping_writers_publish_complete_documents(monkeypatch, tmp_path):
    manager = CacheManager(str(tmp_path))
    documents = [{'writer': 1, 'values': ['a'] * 200}, {'writer': 2, 'values': ['b']}]
    replace = file_io_utils.DirectoryHandle.replace
    ready = threading.Barrier(2)

    def replace_together(directory, source, destination):
        if file_io_utils._fcntl is not None:  # POSIX permits concurrent shared-lock writers.
            ready.wait(timeout=5)
        return replace(directory, source, destination)

    monkeypatch.setattr(file_io_utils.DirectoryHandle, 'replace', replace_together)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda data: manager.save_cache('shared', data), documents))

    assert results == [True, True]
    assert manager.load_cache('shared') in documents
    assert sorted(path.name for path in tmp_path.iterdir()) == [file_io_utils._CACHE_LOCK_NAME, 'shared.json']


def test_failed_replace_preserves_cache_and_removes_partial_file(monkeypatch, tmp_path):
    manager = CacheManager(str(tmp_path))
    assert manager.save_cache('shared', {'valid': 'original'})

    def fail_replace(directory, source, destination):
        raise OSError('injected replacement failure')

    monkeypatch.setattr(file_io_utils.DirectoryHandle, 'replace', fail_replace)
    assert not manager.save_cache('shared', {'valid': 'candidate'})
    assert manager.load_cache('shared') == {'valid': 'original'}
    assert sorted(path.name for path in tmp_path.iterdir()) == [file_io_utils._CACHE_LOCK_NAME, 'shared.json']


def test_new_cache_obeys_normal_file_creation_permissions(tmp_path):
    ordinary = tmp_path / 'ordinary.json'
    ordinary.write_text('{}')
    manager = CacheManager(str(tmp_path))
    assert manager.save_cache('new', {})
    assert stat.S_IMODE((tmp_path / 'new.json').stat().st_mode) == stat.S_IMODE(ordinary.stat().st_mode)


def test_cache_refresh_preserves_existing_reader_permissions(tmp_path):
    target = tmp_path / 'shared.json'
    target.write_text('{}')
    target.chmod(0o640)
    manager = CacheManager(str(tmp_path))
    assert manager.save_cache('shared', {'refreshed': True})
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_private_output_has_private_permissions_at_temporary_creation(monkeypatch, tmp_path):
    target = tmp_path / 'private'
    target.write_text('private data')
    target.chmod(0o600)
    original_chmod = Path.chmod
    checked = []

    def check_before_chmod(path, mode):
        created_mode = stat.S_IMODE(path.stat().st_mode)
        checked.append(created_mode)
        assert created_mode & 0o077 == 0
        return original_chmod(path, mode)

    monkeypatch.setattr(Path, 'chmod', check_before_chmod)
    with atomic_file(target) as handle:
        handle.write('replacement')
    assert checked
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize('mode,value', [('w', 'text café'), ('wb', b'\x00\xff\x80')])
def test_atomic_file_writes_text_and_binary(tmp_path, mode, value):
    path = tmp_path / 'output'
    with atomic_file(path, mode=mode) as handle:
        handle.write(value)
        assert not path.exists()
    assert path.read_bytes() == (value.encode('utf-8') if mode == 'w' else value)
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_file_body_error_keeps_original_output(tmp_path):
    path = tmp_path / 'output'
    path.write_bytes(b'original')
    with pytest.raises(RuntimeError, match='render failed'):
        with atomic_file(path) as handle:
            handle.write('partial')
            raise RuntimeError('render failed')
    assert path.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_file_does_not_write_through_destination_symlink(tmp_path):
    outside = tmp_path / 'outside'
    outside.write_bytes(b'preserved')
    path = tmp_path / 'output'
    path.symlink_to(outside)
    with atomic_file(path) as handle:
        handle.write('replacement')
    assert outside.read_bytes() == b'preserved'
    assert not path.is_symlink()
    assert path.read_text() == 'replacement'


def test_atomic_file_name_collision_never_removes_another_writers_file(monkeypatch, tmp_path):
    monkeypatch.setattr(file_io_utils.uuid, 'uuid4', lambda: SimpleNamespace(hex='occupied'))
    occupied = tmp_path / '.output.occupied.tmp'
    occupied.write_text('another writer')
    with pytest.raises(FileExistsError):
        with atomic_file(tmp_path / 'output'):
            pytest.fail('exclusive creation must fail')
    assert occupied.read_text() == 'another writer'


@pytest.mark.parametrize('rooted', [False, True])
@pytest.mark.parametrize('name', ['x' * 240, 'é' * 120], ids=['ascii-240-bytes', 'unicode-240-bytes'])
def test_valid_long_destinations_use_byte_bounded_temporary_names(tmp_path, rooted, name):
    target = tmp_path / name
    try:
        target.write_text('original')
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG or getattr(error, 'winerror', None) == 206:
            pytest.skip('host does not support this destination pathname')
        raise
    options = {'root': tmp_path} if rooted else {}
    with atomic_file(target, **options) as handle:
        handle.write('replacement')
        temporaries = [path for path in tmp_path.iterdir() if path != target]
        assert len(temporaries) == 1
        try:
            limit = os.pathconf(tmp_path, 'PC_NAME_MAX')
        except (AttributeError, OSError, ValueError):
            limit = 255
        assert len(os.fsencode(temporaries[0].name)) <= (limit if limit > 0 else 255)
        assert target.read_text() == 'original'
    assert target.read_text() == 'replacement'
    assert list(tmp_path.iterdir()) == [target]


def test_bad_encoding_removes_the_exclusively_created_temporary(tmp_path):
    target = tmp_path / 'output'
    target.write_text('preserved')
    with pytest.raises(LookupError):
        with atomic_file(target, encoding='not-a-real-codec'):
            pytest.fail('invalid text encoding must fail before yielding')
    assert target.read_text() == 'preserved'
    assert list(tmp_path.iterdir()) == [target]
