"""Windows no-follow directory-junction metadata must be handled as a leaf."""

import os
import stat
from types import SimpleNamespace

import pytest

from allium.lib import file_io_utils as io


def test_recursive_cleanup_unlinks_child_junction_without_traversal(monkeypatch, tmp_path):
    root, outside = tmp_path / 'site', tmp_path / 'outside'
    junction = root / 'tree' / 'junction'
    junction.mkdir(parents=True)
    outside.mkdir()
    sentinel = outside / 'preserved'
    sentinel.write_text('outside data')
    monkeypatch.setattr(io, '_supports_rooted_fds', lambda: False)
    original_stat = io.DirectoryHandle.stat
    original_unlink = io.DirectoryHandle.unlink
    original_child = io._child_directory
    removed = []

    def junction_metadata(directory, name, **kwargs):
        if name == 'junction':
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755,
                                   st_file_attributes=0x400, st_reparse_tag=0xA0000003)
        return original_stat(directory, name, **kwargs)

    def remove_junction_entry(directory, name):
        if name == 'junction':
            # CPython Windows unlink removes the directory reparse point itself.
            removed.append(name)
            os.rmdir(junction)
        else:
            original_unlink(directory, name)

    def never_visit_junction(directory, name):
        assert name != 'junction', 'junction targets must never be traversed'
        return original_child(directory, name)

    monkeypatch.setattr(io.DirectoryHandle, 'stat', junction_metadata)
    monkeypatch.setattr(io.DirectoryHandle, 'unlink', remove_junction_entry)
    monkeypatch.setattr(io, '_child_directory', never_visit_junction)
    io.safe_rmtree(root / 'tree', root=root)
    assert removed == ['junction']
    assert not (root / 'tree').exists()
    assert sentinel.read_text() == 'outside data'


def test_junction_removal_does_not_allow_writes_through_a_junction(monkeypatch, tmp_path):
    root, outside = tmp_path / 'site', tmp_path / 'outside'
    junction = root / 'junction'
    junction.mkdir(parents=True)
    outside.mkdir()
    original_realpath = os.path.realpath
    monkeypatch.setattr(io, '_supports_rooted_fds', lambda: False)

    def junction_realpath(path):
        return str(outside) if os.fspath(path) == str(junction) else original_realpath(path)

    monkeypatch.setattr(os.path, 'realpath', junction_realpath)
    with pytest.raises(OSError, match='junction'):
        with io.atomic_file(junction / 'output', root=root):
            pytest.fail('write traversal must still reject junctions')
    assert list(outside.iterdir()) == []
