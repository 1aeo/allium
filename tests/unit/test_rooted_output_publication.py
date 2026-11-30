"""Publication remains inside the selected root when descendant paths are swapped."""

import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

from allium.lib import page_writer, site_generator
from allium.lib.charts.svg import Svg
from tests.unit.charts.fixtures import writer


def test_relay_parent_swap_after_render_cannot_write_outside(tmp_path, monkeypatch):
    root, outside = tmp_path / "out", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    fingerprint = "A" * 40
    relay = {"fingerprint": fingerprint, "nickname": "relay", "flags": []}
    relay_set = SimpleNamespace(
        output_dir=str(root), json={"relays": [relay], "sorted": {}}, mp_workers=0,
        base_url="", _aroi_validation_timestamp=None,
    )
    directory = root / "relay" / fingerprint

    class Template:
        def render(self, **kwargs):
            directory.rename(directory.with_name("original"))
            directory.symlink_to(outside, target_is_directory=True)
            return "generated HTML"

    monkeypatch.setattr(page_writer.ENV, "get_template", lambda _name: Template())
    with pytest.raises(OSError):
        page_writer.write_relay_info(relay_set)
    assert not (outside / "index.html").exists()


def test_chart_parent_swap_during_drawing_cannot_write_outside(tmp_path):
    root, outside = tmp_path / "out", tmp_path / "outside"
    directory = root / "relay" / "A"
    directory.mkdir(parents=True)
    outside.mkdir()
    charts = writer([], {}, cache_dir=str(tmp_path / "cache"))
    charts.output_root = str(root)

    def draw():
        directory.rename(directory.with_name("original"))
        directory.symlink_to(outside, target_is_directory=True)
        return Svg(100).finish(40)

    with pytest.raises(OSError):
        charts._save(str(directory), "bandwidth-1m", draw)
    assert not (outside / "bandwidth-1m.svg").exists()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires directory-fd publication")
def test_html_parent_swap_at_temp_open_keeps_publication_anchored(tmp_path, monkeypatch):
    root, outside = tmp_path / "out", tmp_path / "outside"
    directory = root / "relay" / "A"
    directory.mkdir(parents=True)
    outside.mkdir()
    original = directory.with_name("original")
    real_open = os.open
    swapped = False

    def swap_before_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal swapped
        if flags & os.O_CREAT and "index.html" in str(path) and not swapped:
            swapped = True
            directory.rename(original)
            directory.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap_before_open)
    page_writer._write_html(directory / "index.html", "generated", root)
    assert swapped
    assert (original / "index.html").read_text(encoding="utf-8") == "generated"
    assert not (outside / "index.html").exists()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires directory-fd publication")
def test_png_parent_swap_at_hardlink_keeps_publication_anchored(tmp_path, monkeypatch):
    root, outside = tmp_path / "out", tmp_path / "outside"
    directory = root / "relay" / "A"
    directory.mkdir(parents=True)
    outside.mkdir()
    original = directory.with_name("original")
    cache = tmp_path / "cache"
    cache.mkdir()
    charts = writer([], {}, cache_dir=str(cache))
    charts.output_root = str(root)
    charts.cache = str(cache)
    charts.raster = SimpleNamespace(png=lambda *args: b"generated PNG")
    drawing = Svg(100).finish(40)
    real_link = os.link
    swapped = False

    def swap_before_link(*args, **kwargs):
        nonlocal swapped
        if not swapped:
            swapped = True
            directory.rename(original)
            directory.symlink_to(outside, target_is_directory=True)
        return real_link(*args, **kwargs)

    monkeypatch.setattr(os, "link", swap_before_link)
    charts._png(drawing, str(directory / "bandwidth-1m.png"))
    assert swapped
    assert (original / "bandwidth-1m.png").read_bytes() == b"generated PNG"
    assert not (outside / "bandwidth-1m.png").exists()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires directory-fd publication")
def test_static_parent_swap_during_copy_keeps_publication_anchored(tmp_path, monkeypatch):
    root, outside, source = tmp_path / "out", tmp_path / "outside", tmp_path / "source"
    directory = root / "static" / "css"
    directory.mkdir(parents=True)
    outside.mkdir()
    (outside / "style.css").write_text("private", encoding="utf-8")
    (source / "css").mkdir(parents=True)
    (source / "css" / "style.css").write_text("generated", encoding="utf-8")
    original = directory.with_name("original")
    real_copy = site_generator.shutil.copyfileobj
    swapped = False

    def swap_before_copy(*args, **kwargs):
        nonlocal swapped
        if not swapped:
            swapped = True
            directory.rename(original)
            directory.symlink_to(outside, target_is_directory=True)
        return real_copy(*args, **kwargs)

    monkeypatch.setattr(site_generator.shutil, "copyfileobj", swap_before_copy)
    assert site_generator._sync_static_files(str(source), str(root / "static"), str(root)) == (1, 0)
    assert swapped
    assert (original / "style.css").read_text(encoding="utf-8") == "generated"
    assert (outside / "style.css").read_text(encoding="utf-8") == "private"


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires directory-fd publication")
@pytest.mark.parametrize("kind", ["vanity", "pagination"])
def test_cleanup_parent_swap_after_open_uses_pinned_directory(tmp_path, monkeypatch, kind):
    root, outside = tmp_path / "out", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    directory = root / ("example.org" if kind == "vanity" else "misc")
    directory.mkdir()
    filename = "index.html" if kind == "vanity" else "all-page-2.html"
    (directory / filename).write_text("old generated page", encoding="utf-8")
    (outside / filename).write_text("unrelated page", encoding="utf-8")
    inode = directory.stat().st_ino
    original = directory.with_name("original")
    real_listdir = os.listdir
    swapped = False

    def swap_before_listing(path):
        nonlocal swapped
        matches = (isinstance(path, int) and os.fstat(path).st_ino == inode) or path == str(directory)
        if matches and not swapped:
            swapped = True
            directory.rename(original)
            directory.symlink_to(outside, target_is_directory=True)
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", swap_before_listing)
    if kind == "vanity":
        page_writer._cleanup_vanity_sort_files(str(directory), str(root))
    else:
        site_generator._remove_stale_pagination_files(str(directory), "all.html", str(root))

    assert swapped
    assert (outside / filename).read_text(encoding="utf-8") == "unrelated page"
    assert not (original / filename).exists()


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("root_link", [False, True])
def test_full_minimal_cli_with_relative_output(tmp_path, sample_relay_data, portable, root_link):
    """Default-shaped ./www paths work with POSIX fds, portable fallback, and a selected root link."""
    if root_link:
        (tmp_path / "actual").mkdir()
        try:
            (tmp_path / "www").symlink_to(tmp_path / "actual", target_is_directory=True)
        except OSError:
            pytest.skip("creating a selected root symlink is not permitted")
    source = tmp_path / "relays.json"
    source.write_text(json.dumps(sample_relay_data), encoding="utf-8")
    repository = Path(__file__).resolve().parents[2]
    script = textwrap.dedent("""\
        import json, os, runpy, sys
        from pathlib import Path
        if sys.argv[3] == 'portable':
            os.supports_dir_fd = set()
            os.supports_fd = set()
            if hasattr(os, 'fchmod'):
                del os.fchmod
        import lib.coordinator
        import lib.workers
        from lib.file_io_utils import create_cache_manager, create_timestamp_manager
        from lib.relays import Relays
        data = json.loads(Path(sys.argv[1]).read_text())
        data['relays_published'] = '2026-09-30 12:00:00'
        cache = Path('cache').absolute()
        cache.mkdir()
        lib.workers.CACHE_DIR = str(cache)
        lib.workers._cache_manager = create_cache_manager(str(cache))
        lib.workers._timestamp_manager = create_timestamp_manager(str(cache))
        def relay_set(args, progress_logger=None):
            result = Relays(output_dir=args.output_dir, onionoo_url=args.onionoo_details_url,
                            relay_data=data, filter_downtime_days=0, mp_workers=0,
                            base_url=args.base_url, progress_logger=progress_logger)
            block = {'first': '2026-09-01 12:00:00', 'interval': 86400, 'factor': 1000, 'values': [100] * 30}
            bandwidth = {'relays_published': data['relays_published'], 'relays': [
                {'fingerprint': relay['fingerprint'], 'write_history': {'1_month': block},
                 'read_history': {'1_month': block}} for relay in data['relays']]}
            result.enrich_with_api_data(bandwidth_data=bandwidth)
            result.authority_latency_status = {}
            return result
        lib.coordinator.create_relay_set_with_coordinator = relay_set
        entrypoint = sys.argv[2]
        sys.argv = [entrypoint, '--out', './www', '--apis', 'all', '--workers', '0',
                    '--chart-format', 'svg', '--chart-layout', 'charts', '--no-consensus-evaluation',
                    '--no-pressure-history', '--base-url', 'https://metrics.example']
        runpy.run_path(entrypoint, run_name='__main__')
    """)
    result = subprocess.run(
        [sys.executable, "-c", script, str(source), str(repository / "allium" / "allium.py"),
         "portable" if portable else "posix"],
        cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(repository / "allium")),
        capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "www"
    for relative in ("index.html", "misc/all.html", "metrics", "search-index.json", "sitemap.xml", "robots.txt",
                     "static/css/bootstrap.min.css"):
        assert (root / relative).is_file(), relative
    for relay in sample_relay_data["relays"]:
        fingerprint = relay["fingerprint"]
        assert (root / "relay" / fingerprint / "index.html").is_file()
        assert (root / "charts" / "relay" / fingerprint / "bandwidth-1m.svg").is_file()
    assert not (root / "www").exists()
