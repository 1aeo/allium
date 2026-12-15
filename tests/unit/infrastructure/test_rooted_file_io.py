"""Directory-descriptor operations cannot be redirected through planted ancestors."""

import os
import errno
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from allium.lib import file_io_utils as io

requires_rooted_fds = pytest.mark.skipif(
    not io._supports_rooted_fds(), reason='requires the POSIX directory-descriptor backend')


def _symlink(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except NotImplementedError as error:
        pytest.skip(f'symbolic links are unavailable: {error}')
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP) or getattr(error, 'winerror', None) in (50, 1314):
            pytest.skip(f'symbolic links are unavailable: {error}')
        raise


@pytest.fixture
def trees(tmp_path):
    root, outside = tmp_path / 'site', tmp_path / 'outside'
    (root / 'relay' / 'FP').mkdir(parents=True)
    outside.mkdir()
    (root / 'relay' / 'FP' / 'index.html').write_text('old generated page')
    (outside / 'index.html').write_text('outside sentinel')
    return root, outside


def _swap_parent(root, outside):
    parent = root / 'relay' / 'FP'
    retired = root / 'relay' / 'retired'
    parent.rename(retired)
    _symlink(parent, outside, directory=True)
    return retired


def test_planted_ancestor_cannot_receive_generated_files(trees):
    root, outside = trees
    _swap_parent(root, outside)
    with pytest.raises(OSError):
        with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root) as handle:
            handle.write('generated')
    assert (outside / 'index.html').read_text() == 'outside sentinel'
    assert sorted(p.name for p in outside.iterdir()) == ['index.html']


@requires_rooted_fds
def test_ancestor_swapped_after_target_check_does_not_redirect_write(monkeypatch, trees):
    root, outside = trees
    original_stat = os.stat
    swapped = []

    def swap_after_stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == 'index.html' and kwargs.get('dir_fd') is not None and not swapped:
            swapped.append(_swap_parent(root, outside))
        return result

    monkeypatch.setattr(os, 'stat', swap_after_stat)
    with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root) as handle:
        handle.write('generated')
    assert swapped
    assert (swapped[0] / 'index.html').read_text() == 'generated'
    assert (outside / 'index.html').read_text() == 'outside sentinel'
    assert sorted(p.name for p in outside.iterdir()) == ['index.html']


@requires_rooted_fds
def test_ancestor_swapped_before_component_open_is_refused(monkeypatch, trees):
    root, outside = trees
    original_open = os.open
    swapped = []

    def swap_before_open(path, flags, *args, **kwargs):
        if path == 'FP' and kwargs.get('dir_fd') is not None and not swapped:
            swapped.append(_swap_parent(root, outside))
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', swap_before_open)
    with pytest.raises(OSError):
        with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root):
            pytest.fail('planted ancestor must not be opened')
    assert (outside / 'index.html').read_text() == 'outside sentinel'


@requires_rooted_fds
def test_swap_after_mkdir_cannot_redirect_further_directory_creation(monkeypatch, tmp_path):
    root, outside = tmp_path / 'site', tmp_path / 'outside'
    root.mkdir()
    outside.mkdir()
    original_mkdir = os.mkdir

    def swap_created_directory(path, *args, **kwargs):
        result = original_mkdir(path, *args, **kwargs)
        if path == 'contact' and kwargs.get('dir_fd') is not None:
            (root / 'contact').rename(root / 'retired')
            _symlink(root / 'contact', outside, directory=True)
        return result

    monkeypatch.setattr(os, 'mkdir', swap_created_directory)
    with pytest.raises(OSError):
        with io.atomic_file(root / 'contact' / 'HASH' / 'index.html', root=root):
            pytest.fail('newly planted ancestor must not be followed')
    assert list(outside.iterdir()) == []


@requires_rooted_fds
def test_publish_and_cleanup_remain_anchored_after_a_parent_swap(trees):
    root, outside = trees
    with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root) as handle:
        handle.write('generated')
        retired = _swap_parent(root, outside)
    assert (retired / 'index.html').read_text() == 'generated'
    assert sorted(p.name for p in retired.iterdir()) == ['index.html']
    assert (outside / 'index.html').read_text() == 'outside sentinel'


@requires_rooted_fds
def test_failed_write_cleans_its_own_temp_after_ancestor_swap(monkeypatch, trees):
    root, outside = trees
    monkeypatch.setattr(io.uuid, 'uuid4', lambda: SimpleNamespace(hex='owned'))
    unrelated = outside / '.index.html.owned.tmp'
    unrelated.write_text('unrelated outside temporary')
    with pytest.raises(RuntimeError, match='render failed'):
        with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root) as handle:
            handle.write('partial')
            retired = _swap_parent(root, outside)
            raise RuntimeError('render failed')
    assert (retired / 'index.html').read_text() == 'old generated page'
    assert sorted(p.name for p in retired.iterdir()) == ['index.html']
    assert unrelated.read_text() == 'unrelated outside temporary'
    assert (outside / 'index.html').read_text() == 'outside sentinel'


def test_relative_output_root_uses_normal_filesystem_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path('www').mkdir()
    with io.atomic_file('www/contact/HASH/index.html', root='./www') as handle:
        handle.write('generated')
    assert Path('www/contact/HASH/index.html').read_text() == 'generated'
    assert not Path('www/www').exists()


def test_explicit_selected_root_symlink_is_allowed(tmp_path):
    actual, selected = tmp_path / 'actual', tmp_path / 'selected'
    actual.mkdir()
    _symlink(selected, actual, directory=True)
    with io.atomic_file(selected / 'relay' / 'FP' / 'index.html', root=selected) as handle:
        handle.write('generated')
    with io.safe_directory(selected, root=selected) as directory:
        if directory.fd is not None:
            assert os.fstat(directory.fd).st_ino == actual.stat().st_ino
    assert (actual / 'relay' / 'FP' / 'index.html').read_text() == 'generated'


@pytest.mark.parametrize('mode, content', [('w', 'café'), ('wb', b'\x00\xff')])
@pytest.mark.skipif(os.name != 'posix' or not hasattr(os, 'fchmod'), reason='requires POSIX permission semantics')
def test_rooted_atomic_text_binary_permissions_and_visibility(monkeypatch, tmp_path, mode, content):
    target = tmp_path / 'private'
    target.write_bytes(b'original')
    target.chmod(0o600)
    original_fchmod = os.fchmod
    seen = []

    def check_initial_permissions(descriptor, permissions):
        seen.append(stat.S_IMODE(os.fstat(descriptor).st_mode))
        assert seen[-1] & 0o077 == 0
        return original_fchmod(descriptor, permissions)

    monkeypatch.setattr(os, 'fchmod', check_initial_permissions)
    with io.atomic_file(target, mode, root=tmp_path) as handle:
        handle.write(content)
        assert target.read_bytes() == b'original'
    assert seen
    assert target.read_bytes() == (content.encode('utf-8') if mode == 'w' else content)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_rooted_name_collision_does_not_unlink_existing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(io.uuid, 'uuid4', lambda: SimpleNamespace(hex='occupied'))
    occupied = tmp_path / '.output.occupied.tmp'
    occupied.write_text('another writer')
    with pytest.raises(FileExistsError):
        with io.atomic_file(tmp_path / 'output', root=tmp_path):
            pytest.fail('exclusive creation must fail')
    assert occupied.read_text() == 'another writer'


@pytest.mark.parametrize('refuse', [False, True])
def test_rooted_destination_symlink_policy_never_writes_through_it(tmp_path, refuse):
    outside = tmp_path / 'outside'
    outside.write_text('preserved')
    root = tmp_path / 'site'
    root.mkdir()
    target = root / 'index.html'
    _symlink(target, outside)
    if refuse:
        with pytest.raises(OSError, match='symbolic link'):
            with io.atomic_file(target, root=root, refuse_symlink=True):
                pytest.fail('link must be refused')
        assert target.is_symlink()
    else:
        with io.atomic_file(target, root=root) as handle:
            handle.write('generated')
        assert target.read_text() == 'generated' and not target.is_symlink()
    assert outside.read_text() == 'preserved'


@requires_rooted_fds
def test_safe_read_uses_pinned_parent_after_swap(monkeypatch, trees):
    root, outside = trees
    original_open = os.open
    swapped = []

    def swap_after_directory_open(path, flags, *args, **kwargs):
        descriptor = original_open(path, flags, *args, **kwargs)
        if path == 'FP' and kwargs.get('dir_fd') is not None and not swapped:
            swapped.append(_swap_parent(root, outside))
        return descriptor

    monkeypatch.setattr(os, 'open', swap_after_directory_open)
    with io.safe_read(root / 'relay' / 'FP' / 'index.html', 'r', root=root) as handle:
        assert handle.read() == 'old generated page'
    assert swapped


@pytest.mark.parametrize('kind', ['link', 'fifo', 'directory'])
def test_safe_read_refuses_links_and_special_files(tmp_path, kind):
    source = tmp_path / 'source'
    if kind == 'link':
        original = tmp_path / 'original'
        original.write_bytes(b'secret')
        _symlink(source, original)
    elif kind == 'fifo':
        if not hasattr(os, 'mkfifo'):
            pytest.skip('FIFOs are unavailable')
        os.mkfifo(source)
    else:
        source.mkdir()
    with pytest.raises(OSError):
        with io.safe_read(source, root=tmp_path):
            pytest.fail('untrusted/non-regular file must not be read')


def test_rooted_paths_cannot_escape_or_replace_the_root(tmp_path):
    root = tmp_path / 'site'
    root.mkdir()
    for target in (tmp_path / 'outside', root / '..' / 'outside', root):
        with pytest.raises(ValueError):
            with io.atomic_file(target, root=root):
                pytest.fail('invalid rooted path must be refused')
    assert list(root.iterdir()) == []


def test_safe_rmtree_unlinks_child_symlinks_without_visiting_targets(trees):
    root, outside = trees
    _symlink(root / 'relay' / 'FP' / 'linked', outside, directory=True)
    io.safe_rmtree(root / 'relay', root=root)
    assert not (root / 'relay').exists()
    assert (outside / 'index.html').read_text() == 'outside sentinel'


def test_safe_rmtree_refuses_top_symlink_even_when_missing_ok(trees):
    root, outside = trees
    _swap_parent(root, outside)
    with pytest.raises(OSError):
        io.safe_rmtree(root / 'relay' / 'FP', root=root, missing_ok=True)
    assert (outside / 'index.html').read_text() == 'outside sentinel'


@requires_rooted_fds
def test_safe_rmtree_child_swap_after_stat_never_deletes_outside(monkeypatch, trees):
    root, outside = trees
    original_stat = os.stat
    swapped = []

    def swap_after_stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == 'FP' and kwargs.get('dir_fd') is not None and not swapped:
            swapped.append(_swap_parent(root, outside))
        return result

    monkeypatch.setattr(os, 'stat', swap_after_stat)
    with pytest.raises(OSError):
        io.safe_rmtree(root / 'relay', root=root)
    assert swapped
    assert (outside / 'index.html').read_text() == 'outside sentinel'


def test_safe_directory_closes_its_borrowed_descriptor(tmp_path):
    with io.safe_directory(tmp_path, root=tmp_path) as directory:
        descriptor = directory.fd
        if descriptor is not None:
            assert stat.S_ISDIR(os.fstat(descriptor).st_mode)
    if descriptor is not None:
        with pytest.raises(OSError):
            os.fstat(descriptor)
    with pytest.raises(ValueError, match='closed'):
        directory.listdir()


def test_parent_relative_selected_root_is_supported(monkeypatch, tmp_path):
    (tmp_path / 'cwd').mkdir()
    (tmp_path / 'site').mkdir()
    monkeypatch.chdir(tmp_path / 'cwd')
    with io.atomic_file('../site/metrics', root='../site') as handle:
        handle.write('generated')
    with io.safe_read('../site/metrics', 'r', root='../site') as handle:
        assert handle.read() == 'generated'


@pytest.mark.parametrize('operation', ['read', 'write'])
def test_encoding_initialization_failure_closes_file_descriptor_once(monkeypatch, tmp_path, operation):
    target = tmp_path / 'index.html'
    target.write_text('original')
    original_close = os.close
    original_open = os.open
    opened, closed = [], []

    def remember_open(path, flags, *args, **kwargs):
        descriptor = original_open(path, flags, *args, **kwargs)
        if not flags & getattr(os, 'O_DIRECTORY', 0):
            opened.append(descriptor)
        return descriptor

    def remember_close(descriptor):
        closed.append(descriptor)
        return original_close(descriptor)

    monkeypatch.setattr(os, 'open', remember_open)
    monkeypatch.setattr(os, 'close', remember_close)
    context = (io.safe_read(target, 'r', root=tmp_path, encoding='not-a-codec') if operation == 'read'
               else io.atomic_file(target, root=tmp_path, encoding='not-a-codec'))
    with pytest.raises(LookupError):
        with context:
            pytest.fail('invalid encoding must fail')
    assert len(opened) == 1
    assert closed.count(opened[0]) == 1
    assert target.read_text() == 'original'
    assert list(tmp_path.iterdir()) == [target]


def test_successful_publish_does_not_attempt_post_publish_unlink(monkeypatch, tmp_path):
    def forbidden_unlink(*args, **kwargs):
        raise PermissionError('cleanup must not happen after publication')

    monkeypatch.setattr(os, 'unlink', forbidden_unlink)
    with io.atomic_file(tmp_path / 'result', root=tmp_path) as handle:
        handle.write('published')
    assert (tmp_path / 'result').read_text() == 'published'


def test_concurrently_vanished_child_does_not_skip_remaining_cleanup(monkeypatch, tmp_path):
    tree = tmp_path / 'tree'
    tree.mkdir()
    (tree / 'first').write_text('one')
    (tree / 'leftover').write_text('two')
    original_stat = io.DirectoryHandle.stat
    removed = []

    def remove_child_before_stat(directory, name, **kwargs):
        if name == 'first' and not removed:
            directory.unlink(name)
            removed.append(name)
        return original_stat(directory, name, **kwargs)

    monkeypatch.setattr(io.DirectoryHandle, 'stat', remove_child_before_stat)
    io.safe_rmtree(tree, root=tmp_path, missing_ok=True)
    assert removed
    assert not tree.exists()


def test_portable_backend_can_read_write_copy_metadata_and_remove(monkeypatch, tmp_path):
    monkeypatch.setattr(io, '_supports_rooted_fds', lambda: False)
    root = tmp_path / 'site'
    root.mkdir()
    source = root / 'source'
    source.write_bytes(b'original')
    source.chmod(0o640)
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    with io.safe_read(source, root=root) as incoming:
        with io.atomic_file(root / 'nested' / 'output', 'wb', root=root) as outgoing:
            outgoing.write(incoming.read())
            io.copy_metadata(incoming, outgoing)
    with io.safe_directory(root / 'nested', root=root) as directory:
        assert directory.fd is None
        assert directory.listdir() == ['output']
        assert directory.stat('output').st_mtime_ns == source.stat().st_mtime_ns
        with io.safe_directory(root, root=root) as source_directory:
            directory.link_from(source_directory, 'source', 'linked')
        directory.replace('linked', 'renamed')
        assert directory.stat('renamed').st_size == 8
    io.safe_rmtree(root / 'nested', root=root)
    assert sorted(p.name for p in root.iterdir()) == ['source']


def test_portable_backend_still_rejects_existing_descendant_links(monkeypatch, trees):
    monkeypatch.setattr(io, '_supports_rooted_fds', lambda: False)
    root, outside = trees
    _swap_parent(root, outside)
    with pytest.raises(OSError, match='symbolic link'):
        with io.atomic_file(root / 'relay' / 'FP' / 'index.html', root=root):
            pytest.fail('existing ancestor link must be rejected')
    assert (outside / 'index.html').read_text() == 'outside sentinel'


@pytest.mark.parametrize('missing', ['utime_fd', 'fchmod'])
def test_partial_metadata_capabilities_keep_healthy_copy_working(monkeypatch, tmp_path, missing):
    if missing == 'utime_fd':
        monkeypatch.setattr(os, 'supports_fd', {fn for fn in os.supports_fd if fn.__name__ != 'utime'})
    else:
        monkeypatch.delattr(os, 'fchmod', raising=False)
    source = tmp_path / 'source'
    source.write_bytes(b'content')
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    with io.safe_read(source, root=tmp_path) as incoming:
        with io.atomic_file(tmp_path / 'nested' / 'copied', 'wb', root=tmp_path) as outgoing:
            outgoing.write(incoming.read())
            io.copy_metadata(incoming, outgoing)
    target = tmp_path / 'nested' / 'copied'
    assert target.read_bytes() == b'content'
    assert target.stat().st_mtime_ns == source.stat().st_mtime_ns


def test_unrooted_atomic_file_refuses_symlink_and_chmods_via_fd(tmp_path):
    outside = tmp_path / 'outside.txt'
    outside.write_text('keep')
    target = tmp_path / 'target.txt'
    target.write_text('initial')
    target.chmod(0o600)

    with pytest.raises(OSError, match='symbolic link'):
        with io.atomic_file(target, 'w', refuse_symlink=True) as handle:
            handle.write('new content')
            target.unlink()
            _symlink(target, outside)

    assert outside.read_text() == 'keep'
    assert target.is_symlink()


def test_file_io_and_cache_manager_atomic_and_missing_stat(tmp_path):
    manager = io.CacheManager(str(tmp_path))
    assert manager.get_cache_age('missing') is None
    _symlink(tmp_path / 'loop.json', tmp_path / 'loop.json')
    assert manager.get_cache_age('loop') is None
    assert manager.write_text_file('sample.txt', 'hello') is True
    assert (tmp_path / 'sample.txt').read_text() == 'hello'
