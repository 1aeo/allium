"""Atomic staging names fit filesystem byte limits without losing recovery identity."""

import os
import re
import time
from types import SimpleNamespace

import pytest

from allium.lib import file_io_utils as io


def test_short_temporary_name_stays_unchanged(monkeypatch, tmp_path):
    token = 'a' * 32
    monkeypatch.setattr(io.uuid, 'uuid4', lambda: SimpleNamespace(hex=token))
    assert io._temporary_name('index.html', tmp_path) == f'.index.html.{token}.tmp'


@pytest.mark.parametrize('rooted', [False, True])
def test_relay_recovery_tag_survives_long_name_compaction(monkeypatch, tmp_path, rooted):
    monkeypatch.setattr(io.os, 'pathconf', lambda *args: 255, raising=False)
    monkeypatch.setattr(io.os, 'fpathconf', lambda *args: 255, raising=False)
    target = tmp_path / ('é' * 90)  # 180 bytes + recovery tag/nonce exceed 255.
    tag = 'relay-' + 'b' * 32 + '-'
    options = {'root': tmp_path} if rooted else {}
    with io.atomic_file(target, temporary_tag=tag, **options) as handle:
        handle.write('generated')
        temporary, = tmp_path.iterdir()
        assert re.fullmatch(r'\..+\.' + re.escape(tag) + r'[0-9a-f]{32}\.tmp', temporary.name)
        assert len(os.fsencode(temporary.name)) < 128
    assert target.read_text() == 'generated'


@pytest.mark.parametrize('rooted', [False, True])
def test_filesystem_specific_limit_is_used(monkeypatch, tmp_path, rooted):
    monkeypatch.setattr(io.os, 'pathconf', lambda *args: 64, raising=False)
    monkeypatch.setattr(io.os, 'fpathconf', lambda *args: 64, raising=False)
    target = tmp_path / ('é' * 30)  # 60 bytes: valid, but the unshortened temporary exceeds 64.
    options = {'root': tmp_path} if rooted else {}
    with io.atomic_file(target, **options) as handle:
        handle.write('generated')
        temporary, = tmp_path.iterdir()
        assert len(os.fsencode(temporary.name)) <= 64
    assert target.read_text() == 'generated'


def test_missing_pathconf_uses_portable_limit(monkeypatch, tmp_path):
    monkeypatch.delattr(io.os, 'pathconf', raising=False)
    monkeypatch.delattr(io.os, 'fpathconf', raising=False)
    name = io._temporary_name('é' * 120, tmp_path)
    assert len(os.fsencode(name)) <= 255
    assert re.search(r'\.[0-9a-f]{32}\.tmp$', name)


@pytest.mark.skipif(io._fcntl is None and io._msvcrt is None, reason='cache reclamation needs file locking')
def test_compacted_cache_names_remain_reclaimable(monkeypatch, tmp_path):
    monkeypatch.setattr(io.os, 'pathconf', lambda *args: 64, raising=False)
    monkeypatch.setattr(io.os, 'fpathconf', lambda *args: 64, raising=False)
    original_replace = io.DirectoryHandle.replace
    names = []

    def record(directory, source, destination):
        names.append(source)
        return original_replace(directory, source, destination)

    monkeypatch.setattr(io.DirectoryHandle, 'replace', record)
    manager = io.CacheManager(str(tmp_path))
    key = 'x' * 54
    assert manager.save_cache(key, {'complete': True})
    assert manager.load_cache(key) == {'complete': True}
    assert len(names) == 1 and len(os.fsencode(names[0])) <= 64
    assert io._CACHE_TEMP_NAME.fullmatch(names[0])
    orphan = tmp_path / names[0]
    orphan.write_text('stale partial')
    old = time.time() - io._CACHE_TEMP_MAX_AGE - 1
    os.utime(orphan, (old, old))
    assert manager.cleanup_stale_temporaries() == 1
    assert not orphan.exists()


@pytest.mark.parametrize('tag', ['cache-', 'json.cache-', '../escape'])
def test_generic_writer_cannot_impersonate_cooperating_cache_namespace(tmp_path, tag):
    with pytest.raises(ValueError):
        with io.atomic_file(tmp_path / 'data.json', temporary_tag=tag):
            pytest.fail('reserved or unsafe tag must be rejected')
    assert list(tmp_path.iterdir()) == []
