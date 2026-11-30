"""Regression test: search-index.json must be byte-deterministic.

The parallel path used to merge per-batch lookup dicts via as_completed,
so JSON key insertion order depended on thread completion order and the
file byte-differed run-to-run (breaking byte-level regression diffs of
generated site trees). Batches now merge in submission order and the
lookup maps are sorted at serialization.
"""

import json

import pytest

from allium.lib.search_index import PARALLEL_THRESHOLD, generate_search_index


def test_implicit_parent_resolves_links_before_parent_traversal(tmp_path):
    releases = tmp_path / "releases"
    (releases / "current").mkdir(parents=True)
    (tmp_path / "selected").symlink_to(releases / "current", target_is_directory=True)
    output = tmp_path / "selected" / ".." / "index.json"
    stats = generate_search_index({"relays": [], "sorted": {}}, str(output))
    assert (releases / "index.json").is_file()
    assert not (tmp_path / "index.json").exists()
    assert stats["file_size_bytes"] == (releases / "index.json").stat().st_size


def test_resolving_implicit_parent_does_not_follow_final_output_link(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("private", encoding="utf-8")
    (actual / "index.json").symlink_to(outside)
    selected = tmp_path / "selected"
    selected.symlink_to(actual, target_is_directory=True)
    stats = generate_search_index({"relays": [], "sorted": {}}, str(selected / "index.json"))
    assert outside.read_text(encoding="utf-8") == "private"
    assert not (actual / "index.json").is_symlink()
    assert stats["file_size_bytes"] == (actual / "index.json").stat().st_size


def test_explicit_search_root_keeps_descendant_no_follow_protection(tmp_path):
    root, outside = tmp_path / "out", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "selected").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        generate_search_index({"relays": [], "sorted": {}}, str(root / "selected" / "index.json"),
                              output_root=str(root))
    assert not (outside / "index.json").exists()


def _synthetic_relays(count):
    relays = []
    for i in range(count):
        relays.append({
            'fingerprint': f'{i:040X}',
            'nickname': f'relay{i}',
            'as': f'AS{i % 400}',
            'as_name': f'Provider {i % 400} GmbH',
            'country': ['de', 'us', 'fr', 'nl', 'se'][i % 5],
            'country_name': ['Germany', 'United States', 'France',
                             'Netherlands', 'Sweden'][i % 5],
            'platform': f'Tor 0.4.{i % 3}.x on Linux',
            'flags': ['Running', 'Fast'] + (['Exit'] if i % 4 == 0 else []),
            'contact': f'op{i % 300} AT example DOT org',
        })
    return relays


@pytest.mark.parametrize('relay_count', [PARALLEL_THRESHOLD + 200])
def test_search_index_byte_deterministic_parallel(tmp_path, relay_count):
    relays_data = {
        'relays': _synthetic_relays(relay_count),
        'sorted': {'family': {}},
        'relays_published': '2026-05-05 00:00:00',
    }
    outputs = []
    for run in range(2):
        output_path = tmp_path / f'index-{run}.json'
        generate_search_index(relays_data, str(output_path), use_parallel=True)
        outputs.append(output_path.read_bytes())

    assert outputs[0] == outputs[1], (
        "search-index.json is not byte-deterministic across identical runs")

    # Sanity: semantically valid and the parallel path really ran over the
    # threshold-sized dataset
    index = json.loads(outputs[0])
    assert index['meta']['relay_count'] == relay_count
    assert list(index['lookups']['as_names']) == sorted(index['lookups']['as_names'])
    assert list(index['lookups']['country_names']) == sorted(index['lookups']['country_names'])


def test_parallel_and_sequential_lookups_agree(tmp_path):
    relays_data = {
        'relays': _synthetic_relays(PARALLEL_THRESHOLD + 200),
        'sorted': {'family': {}},
        'relays_published': '2026-05-05 00:00:00',
    }
    par_path = tmp_path / 'par.json'
    seq_path = tmp_path / 'seq.json'
    generate_search_index(relays_data, str(par_path), use_parallel=True)
    generate_search_index(relays_data, str(seq_path), use_parallel=False)
    assert par_path.read_bytes() == seq_path.read_bytes()
    par = json.loads(par_path.read_bytes())
    seq = json.loads(seq_path.read_bytes())
    assert par['lookups'] == seq['lookups']
    assert par['relays'] == seq['relays']
