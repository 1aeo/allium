"""Streaming metrics writes must not follow a planted temporary-file link."""

from types import SimpleNamespace

from allium.lib.prometheus_metrics import generate_prometheus_metrics


def test_metrics_does_not_overwrite_a_temporary_symlink_target(tmp_path):
    output = tmp_path / 'output'
    output.mkdir()
    outside = tmp_path / 'important.txt'
    outside.write_text('keep this', encoding='utf-8')
    (output / 'metrics.tmp').symlink_to(outside)
    relay_set = SimpleNamespace(json={'relays': []})

    generate_prometheus_metrics(relay_set, str(output))

    assert outside.read_text(encoding='utf-8') == 'keep this'
    assert (output / 'metrics').read_text(encoding='utf-8').endswith('# EOF\n\n')


def test_metrics_preserves_published_file_when_generation_fails(tmp_path, monkeypatch):
    from allium.lib import prometheus_metrics

    published = tmp_path / 'metrics'
    published.write_text('last good metrics', encoding='utf-8')

    def fail(*args):
        raise ValueError('malformed source')

    monkeypatch.setattr(prometheus_metrics, '_write_meta_section', fail)
    import pytest
    with pytest.raises(ValueError, match='malformed source'):
        generate_prometheus_metrics(SimpleNamespace(json={'relays': []}), str(tmp_path))
    assert published.read_text(encoding='utf-8') == 'last good metrics'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['metrics']
