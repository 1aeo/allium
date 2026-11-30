"""Killed cache writers leave reclaimable partials without endangering live writers."""

import errno
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from allium.lib import file_io_utils as io


pytestmark = pytest.mark.skipif(
    io._fcntl is None and io._msvcrt is None, reason='cache reclamation needs advisory file locking')


def _symlink(path, target):
    """Keep link tests active unless this account or filesystem cannot create links."""
    try:
        path.symlink_to(target)
    except NotImplementedError:
        pytest.skip('symlinks are unavailable on this platform')
    except OSError as error:
        unsupported = {getattr(errno, name) for name in ('ENOSYS', 'ENOTSUP', 'EOPNOTSUPP') if hasattr(errno, name)}
        if getattr(error, 'winerror', None) == 1314 or error.errno in unsupported:
            pytest.skip('symlink creation requires an unavailable capability or privilege')
        raise


def _partial(directory, number, age=None):
    path = directory / f'.onionoo_uptime.json.cache-{number:032x}.tmp'
    path.write_bytes(b'partial cache')
    if age is not None:
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
    return path


@contextmanager
def _paused_writer(tmp_path):
    """Pause a real cache writer after closing its data handle, before publication."""
    cache = tmp_path / 'cache'
    cache.mkdir(exist_ok=True)
    ready, release = tmp_path / 'ready', tmp_path / 'release'
    script = '''
import os, sys, time
from pathlib import Path
from allium.lib import file_io_utils as io
cache, ready, release = map(Path, sys.argv[1:])
original = io.DirectoryHandle.replace
legacy = Path.replace
def pause(source):
    marker = ready.with_name(ready.name + '.tmp')
    marker.write_text(str(source))
    os.replace(marker, ready)
    while not release.exists():
        time.sleep(0.01)
def publish(directory, source, destination):
    pause(source)
    return original(directory, source, destination)
def old_publish(source, destination):
    pause(source)
    return legacy(source, destination)
io.DirectoryHandle.replace = publish
Path.replace = old_publish
assert io.CacheManager(str(cache)).save_cache('onionoo_uptime', {'payload': 'x' * (1024 * 1024)})
'''
    process = subprocess.Popen(
        [sys.executable, '-c', script, str(cache), str(ready), str(release)],
        cwd=Path(io.__file__).resolve().parents[2], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), process.communicate(timeout=5)
        partial = Path(ready.read_text())
        if not partial.is_absolute():
            partial = cache / partial
        assert partial.stat().st_size >= 1024 * 1024
        yield process, cache, partial, release
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def test_next_save_reclaims_a_stale_partial_from_a_killed_writer(tmp_path):
    with _paused_writer(tmp_path) as (process, cache, partial, _release):
        process.kill()  # SIGKILL/TerminateProcess: no Python finally blocks execute.
        process.wait(timeout=10)
        assert partial.exists()
        old = time.time() - io._CACHE_TEMP_MAX_AGE - 1
        os.utime(partial, (old, old))
        manager = io.CacheManager(str(cache))
        assert manager.save_cache('fresh', {'complete': True})
        assert not partial.exists()
        assert manager.load_cache('fresh') == {'complete': True}


def test_paused_live_writer_is_preserved_even_when_its_partial_is_old(tmp_path):
    with _paused_writer(tmp_path) as (process, cache, partial, release):
        old = time.time() - io._CACHE_TEMP_MAX_AGE - 1
        os.utime(partial, (old, old))
        manager = io.CacheManager(str(cache))
        assert manager.cleanup_stale_temporaries() == 0
        assert partial.exists()
        release.touch()
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stdout + stderr
        assert len(manager.load_cache('onionoo_uptime')['payload']) == 1024 * 1024


def test_recent_partial_is_kept_and_reclamation_is_bounded(tmp_path, monkeypatch):
    recent = _partial(tmp_path, 1)
    expired = [_partial(tmp_path, number, io._CACHE_TEMP_MAX_AGE + 1) for number in (2, 3, 4)]
    monkeypatch.setattr(io, '_CACHE_TEMP_MAX_REMOVALS', 2)
    manager = io.CacheManager(str(tmp_path))
    assert manager.save_cache('fresh', {})
    assert recent.exists()
    assert sum(path.exists() for path in expired) == 1
    assert manager.cleanup_stale_temporaries() == 1
    assert recent.exists()


def test_unrelated_legacy_and_linked_files_are_untouched(tmp_path):
    cache = tmp_path / 'cache'
    cache.mkdir()
    outside = tmp_path / 'outside'
    outside.write_bytes(b'unrelated bytes')
    names = ['notes.tmp', f'.old.json.{1:032x}.tmp', f'.page.html.cache-{2:032x}.tmp']
    for name in names:
        (cache / name).write_bytes(b'preserved')
    link = cache / f'.linked.json.cache-{3:032x}.tmp'
    _symlink(link, outside)
    hard_link = cache / f'.hardlinked.json.cache-{4:032x}.tmp'
    os.link(outside, hard_link)
    directory = cache / f'.directory.json.cache-{5:032x}.tmp'
    directory.mkdir()
    old = time.time() - io._CACHE_TEMP_MAX_AGE - 1
    for path in [outside, directory] + [cache / name for name in names]:
        os.utime(path, (old, old))
    before = outside.stat()
    assert io.CacheManager(str(cache)).cleanup_stale_temporaries() == 0
    assert outside.read_bytes() == b'unrelated bytes'
    assert outside.stat().st_mtime_ns == before.st_mtime_ns
    assert outside.stat().st_nlink == before.st_nlink
    assert link.is_symlink() and hard_link.exists() and directory.is_dir()
    assert all((cache / name).read_bytes() == b'preserved' for name in names)


def test_lock_file_cannot_be_a_link_to_an_unrelated_file(tmp_path):
    cache = tmp_path / 'cache'
    cache.mkdir()
    outside = tmp_path / 'outside'
    outside.write_bytes(b'preserved')
    _symlink(cache / io._CACHE_LOCK_NAME, outside)
    assert not io.CacheManager(str(cache)).save_cache('fresh', {})
    assert outside.read_bytes() == b'preserved'
    assert not (cache / 'fresh.json').exists()


def test_cache_lock_creation_obeys_normal_umask(tmp_path):
    ordinary = tmp_path / 'ordinary'
    ordinary.write_bytes(b'')
    assert io.CacheManager(str(tmp_path)).save_cache('fresh', {})
    lock = tmp_path / io._CACHE_LOCK_NAME
    assert stat.S_IMODE(lock.stat().st_mode) == stat.S_IMODE(ordinary.stat().st_mode)
    assert lock.read_bytes() == b''


def test_cleanup_scan_failure_does_not_block_fresh_cache(monkeypatch, tmp_path):
    def denied(directory):
        raise PermissionError('directory listing denied')

    monkeypatch.setattr(io.DirectoryHandle, 'scandir', denied)
    manager = io.CacheManager(str(tmp_path))
    assert manager.save_cache('fresh', {'complete': True})
    assert manager.load_cache('fresh') == {'complete': True}


def test_non_cache_atomic_writes_never_run_reclamation(monkeypatch, tmp_path):
    def unexpected(*args):
        pytest.fail('HTML/output writes must not scan for orphan caches')

    monkeypatch.setattr(io, '_reclaim_cache_temporaries', unexpected)
    with io.atomic_file(tmp_path / 'index.html', root=tmp_path) as handle:
        handle.write('generated')
    assert list(tmp_path.iterdir()) == [tmp_path / 'index.html']


def test_unknown_locking_platform_keeps_unreclaimable_atomic_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(io, '_fcntl', None)
    monkeypatch.setattr(io, '_msvcrt', None)
    expired = _partial(tmp_path, 1, io._CACHE_TEMP_MAX_AGE + 1)
    original_replace = io.DirectoryHandle.replace
    names = []

    def record(directory, source, destination):
        names.append(source)
        return original_replace(directory, source, destination)

    monkeypatch.setattr(io.DirectoryHandle, 'replace', record)
    assert io.CacheManager(str(tmp_path)).save_cache('fresh', {})
    assert expired.exists()
    assert names and all('.cache-' not in name for name in names)


@pytest.mark.parametrize('code', [errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOLCK])
def test_filesystem_without_locks_keeps_atomic_caching_without_reaping(monkeypatch, tmp_path, code):
    def unavailable(*args):
        raise OSError(code, 'advisory locks unavailable')

    monkeypatch.setattr(io, '_fcntl', SimpleNamespace(LOCK_EX=1, LOCK_SH=2, LOCK_NB=4, flock=unavailable))
    expired = _partial(tmp_path, 1, io._CACHE_TEMP_MAX_AGE + 1)
    original_replace = io.DirectoryHandle.replace
    names = []

    def record(directory, source, destination):
        names.append(source)
        return original_replace(directory, source, destination)

    monkeypatch.setattr(io.DirectoryHandle, 'replace', record)
    manager = io.CacheManager(str(tmp_path))
    assert manager.save_cache('fresh', {'complete': True})
    assert manager.load_cache('fresh') == {'complete': True}
    assert expired.exists()
    assert names and all('.cache-' not in name for name in names)


def test_concurrent_lock_creation_reopens_the_winning_inode(monkeypatch, tmp_path):
    original_open = io.DirectoryHandle.open
    created = []

    def concurrent_create(directory, name, flags, mode=0o666):
        if name == io._CACHE_LOCK_NAME and flags & os.O_CREAT and not created:
            descriptor = original_open(directory, name, flags, mode)
            created.append(os.fstat(descriptor).st_ino)
            os.close(descriptor)
            raise FileExistsError('another cache writer created the lock')
        return original_open(directory, name, flags, mode)

    monkeypatch.setattr(io.DirectoryHandle, 'open', concurrent_create)
    assert io.CacheManager(str(tmp_path)).save_cache('fresh', {})
    assert created == [(tmp_path / io._CACHE_LOCK_NAME).stat().st_ino]


@pytest.mark.skipif(io._fcntl is None, reason='POSIX flock supports read-only descriptors')
def test_read_only_existing_lock_does_not_prevent_cache_updates(tmp_path):
    lock = tmp_path / io._CACHE_LOCK_NAME
    lock.touch(mode=0o444)
    assert io.CacheManager(str(tmp_path)).save_cache('fresh', {'updated': True})
    assert stat.S_IMODE(lock.stat().st_mode) == 0o444


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='requires named pipes')
def test_fifo_cache_lock_is_rejected_without_blocking(tmp_path):
    os.mkfifo(tmp_path / io._CACHE_LOCK_NAME)
    result = subprocess.run([
        sys.executable, '-c',
        'import sys; from allium.lib.file_io_utils import CacheManager; '
        'print(CacheManager(sys.argv[1]).save_cache("fresh", {}) is None)',
        str(tmp_path),
    ], cwd=Path(io.__file__).resolve().parents[2], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.rstrip().endswith('True')
    assert not (tmp_path / 'fresh.json').exists()


@pytest.mark.skipif(io._fcntl is None, reason='simulates Linux NFS flock access requirements')
@pytest.mark.parametrize('read_only', [False, True])
def test_nfs_exclusive_lock_access_does_not_prevent_cache_saves(monkeypatch, tmp_path, read_only):
    fcntl = io._fcntl
    flock = fcntl.flock
    original_open = io.DirectoryHandle.open
    (tmp_path / io._CACHE_LOCK_NAME).touch()
    orphan = _partial(tmp_path, 9, io._CACHE_TEMP_MAX_AGE + 1)

    def access_check(directory, name, flags, mode=0o666):
        if read_only and name == io._CACHE_LOCK_NAME and flags & os.O_ACCMODE == os.O_RDWR:
            raise PermissionError('shared lock file permits reads only')
        return original_open(directory, name, flags, mode)

    def nfs_flock(descriptor, operation):
        access = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
        if operation & fcntl.LOCK_EX and access == os.O_RDONLY:
            raise OSError(errno.EBADF, 'NFS exclusive lock requires write access')
        return flock(descriptor, operation)

    monkeypatch.setattr(io.DirectoryHandle, 'open', access_check)
    monkeypatch.setattr(fcntl, 'flock', nfs_flock)
    manager = io.CacheManager(str(tmp_path))
    assert manager.save_cache('fresh', {'complete': True})
    assert manager.load_cache('fresh') == {'complete': True}
    assert orphan.exists() is read_only


@pytest.mark.skipif(io._fcntl is None, reason='requires POSIX lock error injection')
def test_unexpected_reclamation_lock_error_is_not_suppressed(monkeypatch, tmp_path):
    def broken_lock(descriptor, operation):
        raise OSError(errno.EIO, 'unexpected I/O error')

    monkeypatch.setattr(io._fcntl, 'flock', broken_lock)
    with pytest.raises(OSError) as failed:
        io.CacheManager(str(tmp_path)).cleanup_stale_temporaries()
    assert failed.value.errno == errno.EIO


@pytest.mark.skipif(io._fcntl is None, reason='exercise CRT protocol with real locks on this POSIX host')
def test_windows_lock_protocol_reclaims_orphans_and_preserves_active_writers(tmp_path, monkeypatch):
    fcntl = io._fcntl

    class CrtLocks:
        LK_NBLCK, LK_UNLCK = 1, 2
        conflicts = 0
        waiting = threading.Event()

        @classmethod
        def locking(cls, descriptor, operation, size):
            assert os.lseek(descriptor, 0, os.SEEK_CUR) == 0 and size == 1
            flags = fcntl.LOCK_UN if operation == cls.LK_UNLCK else fcntl.LOCK_EX | fcntl.LOCK_NB
            try:
                fcntl.flock(descriptor, flags)
            except BlockingIOError:
                cls.conflicts += 1
                if cls.conflicts >= 2:  # Failed reaper, then blocked writer acquisition.
                    cls.waiting.set()
                raise OSError(errno.EACCES, 'locked') from None

    monkeypatch.setattr(io, '_fcntl', None)
    monkeypatch.setattr(io, '_msvcrt', CrtLocks)
    old = _partial(tmp_path, 1, io._CACHE_TEMP_MAX_AGE + 1)
    manager = io.CacheManager(str(tmp_path))
    assert manager.save_cache('fresh', {})
    assert not old.exists()
    active = _partial(tmp_path, 2, io._CACHE_TEMP_MAX_AGE + 1)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with io.safe_directory(tmp_path, root=tmp_path) as parent, io._cache_lock_file(parent) as descriptor:
            assert io._cache_lock(descriptor, exclusive=False, blocking=True)
            try:
                assert manager.cleanup_stale_temporaries() == 0
                assert active.exists()
                CrtLocks.conflicts = 0
                CrtLocks.waiting.clear()
                writing = executor.submit(manager.save_cache, 'second', {'complete': True})
                assert CrtLocks.waiting.wait(timeout=5)
                assert not writing.done()
                assert not list(tmp_path.glob('.second.json.cache-*.tmp'))
                assert active.exists()
            finally:
                io._cache_unlock(descriptor)
        assert writing.result(timeout=5)
    assert manager.cleanup_stale_temporaries() == 1
