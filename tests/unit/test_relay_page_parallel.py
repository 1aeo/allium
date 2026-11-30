"""Tests for parallel page generation in page_writer."""

import os
import errno
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from allium.lib import page_writer


class _FakeRenderer:
    """Writes one marker file per relay; a worker dies on the poisoned relay."""

    parent_pid = None
    poisoned = None

    def __init__(self, relay_set, output_path, relays):
        self.relay_set = relay_set
        self.output_path = output_path

    def write(self, relay):
        if os.getpid() != self.parent_pid and relay["fingerprint"] == self.poisoned:
            os._exit(1)  # simulate a worker killed by the OOM killer
        with open(os.path.join(self.output_path, relay["fingerprint"]), "w") as f:
            f.write(str(os.getpid()))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
@pytest.mark.parametrize("poisoned", [None, f"{7:040X}"], ids=["parallel", "worker_dies"])
def test_relay_pages_render_in_parallel_or_fall_back(tmp_path, monkeypatch, poisoned):
    monkeypatch.setattr(page_writer, "_RelayPageRenderer", _FakeRenderer)
    monkeypatch.setattr(_FakeRenderer, "parent_pid", os.getpid())
    monkeypatch.setattr(_FakeRenderer, "poisoned", poisoned)
    relay_set = SimpleNamespace(
        json={"relays": [{"fingerprint": f"{i:040X}"} for i in range(120)]},
        output_dir=str(tmp_path), mp_workers=2, progress_logger=Mock())

    page_writer.write_relay_info(relay_set)

    written = os.listdir(tmp_path / "relay")
    assert len(written) == 120
    writers = {(tmp_path / "relay" / name).read_text() for name in written}
    if poisoned is None:  # every page rendered by a worker
        assert str(os.getpid()) not in writers
        assert relay_set.mp_workers == 2
    else:  # a worker died: the parent re-rendered every page
        assert writers == {str(os.getpid())}
        assert relay_set.mp_workers == 0


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
def test_worker_death_recovery_removes_only_its_runs_abandoned_html(tmp_path, monkeypatch):
    parent_pid = os.getpid()
    poisoned = f"{7:040X}"
    foreign = '.index.html.relay-other-build-' + 'f' * 32 + '.tmp'
    original_atomic_file = page_writer.atomic_file

    class Template:
        def render(self, **kwargs):
            return '<p>complete relay page</p>'

    @contextmanager
    def die_during_staging(path, *args, **kwargs):
        with original_atomic_file(path, *args, **kwargs) as handle:
            if os.getpid() != parent_pid and Path(path).parent.name == poisoned:
                handle.write('unfinished relay page')
                handle.flush()
                (Path(path).parent / foreign).write_text('another live build', encoding='utf-8')
                os._exit(1)
            yield handle

    monkeypatch.setattr(page_writer.ENV, 'get_template', lambda _name: Template())
    monkeypatch.setattr(page_writer, 'atomic_file', die_during_staging)
    relay_set = SimpleNamespace(
        json={'relays': [{'fingerprint': f'{i:040X}', 'nickname': f'r{i}', 'flags': []} for i in range(120)]},
        output_dir=str(tmp_path), mp_workers=2, progress_logger=Mock(),
        base_url='', _aroi_validation_timestamp=None,
    )
    page_writer.write_relay_info(relay_set)
    assert relay_set.mp_workers == 0
    assert len(list((tmp_path / 'relay').rglob('index.html'))) == 120
    assert all(path.read_text(encoding='utf-8') == '<p>complete relay page</p>'
               for path in (tmp_path / 'relay').rglob('index.html'))
    remaining = list((tmp_path / 'relay').rglob('.*.tmp'))
    assert remaining == [tmp_path / 'relay' / poisoned / foreign]
    assert remaining[0].read_text(encoding='utf-8') == 'another live build'


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
@pytest.mark.parametrize('stage', ['svg', 'png_link', 'png_copy'])
@pytest.mark.parametrize('layout', ['beside', 'charts'])
def test_worker_recovery_also_removes_its_public_chart_staging(tmp_path, monkeypatch, stage, layout):
    from allium.lib.charts import render
    from allium.lib.charts.svg import Svg
    from allium.lib.file_io_utils import DirectoryHandle
    parent_pid = os.getpid()
    poisoned = f'{7:040X}'
    foreign = '.bandwidth-1m.svg.relay-other-build-' + 'f' * 32 + '.tmp'
    original_atomic_file, original_link = render.atomic_file, DirectoryHandle.link_from
    cache = tmp_path / 'private-cache'
    cache.mkdir()

    class Template:
        def render(self, **kwargs):
            return '<p>complete relay page</p>'

    class TinyCharts(render.ChartWriter):
        def relay(self, relay, directory):
            self._save(directory, 'bandwidth-1m', lambda: Svg(100).finish(40))
            return {}, {}

    @contextmanager
    def die_during_chart_copy(path, *args, **kwargs):
        with original_atomic_file(path, *args, **kwargs) as handle:
            if (stage in ('svg', 'png_copy') and os.getpid() != parent_pid
                    and Path(path).parent.name == poisoned):
                handle.write(b'unfinished chart')
                handle.flush()
                (Path(path).parent / foreign).write_text('another live build', encoding='utf-8')
                os._exit(1)
            yield handle

    def die_after_link(directory, source_directory, source, destination, **kwargs):
        if stage == 'png_copy':
            raise OSError(errno.EXDEV, 'separate output filesystem')
        original_link(directory, source_directory, source, destination, **kwargs)
        if stage == 'png_link' and os.getpid() != parent_pid and directory.path.name == poisoned:
            (directory.path / foreign).write_text('another live build', encoding='utf-8')
            os._exit(1)

    monkeypatch.setattr(page_writer.ENV, 'get_template', lambda _name: Template())
    monkeypatch.setattr(render, 'atomic_file', die_during_chart_copy)
    monkeypatch.setattr(DirectoryHandle, 'link_from', die_after_link)
    relay_set = SimpleNamespace(
        json={'relays': [{'fingerprint': f'{i:040X}', 'nickname': f'r{i}', 'flags': []} for i in range(120)]},
        output_dir=str(tmp_path), mp_workers=2, progress_logger=Mock(),
        base_url='', _aroi_validation_timestamp=None, bandwidth_data=None, uptime_data=None,
    )
    chart_root = str(tmp_path / 'charts') if layout == 'charts' else None
    charts = TinyCharts(relay_set, 'svg', cache_dir=str(cache), root=chart_root)
    if stage != 'svg':
        charts.ext = 'png'
        charts.raster = SimpleNamespace(png=lambda *args: b'complete chart')
    relay_set.chart_writer = charts
    page_writer.write_relay_info(relay_set)
    assert relay_set.mp_workers == 0
    assert len(list((tmp_path / 'relay').rglob('index.html'))) == 120
    chart_output = tmp_path / 'charts' / 'relay' if layout == 'charts' else tmp_path / 'relay'
    assert len(list(chart_output.rglob('bandwidth-1m.' + charts.ext))) == 120
    remaining = list(chart_output.rglob('.*.tmp'))
    assert remaining == [chart_output / poisoned / foreign]
    assert remaining[0].read_text(encoding='utf-8') == 'another live build'
    assert charts.output_temporary_tag == ''


@pytest.mark.parametrize("items, workers, chunksize", [
    (0, 4, 1), (1, 4, 1), (8, 2, 1), (9, 2, 2), (113, 4, 8), (150, 2, 19),
])
def test_pool_map_chunksize_matches_pool_map_default(items, workers, chunksize):
    """Every worker gets several chunks, as multiprocessing.Pool.map chose."""
    assert page_writer._pool_map_chunksize(items, workers) == chunksize
