"""Tests for robots.txt and sitemap generation."""

import os
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from allium.lib import search_discovery, seo
from allium.lib.search_discovery import (
    SITEMAP_NAMESPACE,
    _canonical_urls_from_html,
    _pack_sitemap_urls,
    _route_for_html,
    _serialize_xml,
    _urlset,
    generate_search_discovery,
)


def test_route_for_html_uses_public_canonical_forms():
    assert _route_for_html("index.html") == "/"
    assert _route_for_html("relay/ABC/index.html") == "/relay/ABC/"
    assert _route_for_html("misc/all.html") == "/misc/all"
    assert _route_for_html("404.html") is None


def test_generates_exact_robots_and_valid_sitemap(temp_dir):
    os.makedirs(os.path.join(temp_dir, "relay", "ABC"))
    canonicals = {
        "index.html": "https://metrics.1aeo.com/",
        "top500.html": "https://metrics.1aeo.com/top500",
        "relay/ABC/index.html": "https://metrics.1aeo.com/relay/ABC/",
    }
    for relative in (*canonicals, "404.html"):
        destination = os.path.join(temp_dir, relative)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(destination, "w", encoding="utf-8") as handle:
            canonical = canonicals.get(relative, "")
            handle.write(
                "<!doctype html><html><head><title>public</title>"
                f'<link rel="canonical" href="{canonical}">'
                "</head><body></body></html>"
            )

    stats = generate_search_discovery(temp_dir, "https://metrics.1aeo.com/")

    assert stats == {
        "generated": True,
        "url_count": 3,
        "sitemap_count": 1,
        "html_count": 3,
        "noindex_count": 0,
    }
    with open(os.path.join(temp_dir, "robots.txt"), encoding="utf-8") as handle:
        assert handle.read() == (
            "User-agent: *\n"
            "Allow: /\n"
            "Sitemap: https://metrics.1aeo.com/sitemap.xml\n"
        )

    root = ET.parse(os.path.join(temp_dir, "sitemap.xml")).getroot()
    assert root.tag == f"{{{SITEMAP_NAMESPACE}}}urlset"
    locations = [
        node.text for node in root.findall(f"{{{SITEMAP_NAMESPACE}}}url/{{{SITEMAP_NAMESPACE}}}loc")
    ]
    assert locations == [
        "https://metrics.1aeo.com/",
        "https://metrics.1aeo.com/relay/ABC/",
        "https://metrics.1aeo.com/top500",
    ]


def test_generates_discovery_for_prefixed_public_base_url(temp_dir):
    destination = os.path.join(temp_dir, "index.html")
    with open(destination, "w", encoding="utf-8") as handle:
        handle.write(
            "<!doctype html><html><head>"
            '<link rel="canonical" '
            'href="https://example.com/tor-metrics/">'
            "</head><body></body></html>"
        )

    stats = generate_search_discovery(
        temp_dir, "https://example.com/tor-metrics/"
    )

    assert stats["url_count"] == 1
    with open(os.path.join(temp_dir, "robots.txt"), encoding="utf-8") as handle:
        assert handle.read() == (
            "User-agent: *\n"
            "Allow: /\n"
            "Sitemap: https://example.com/tor-metrics/sitemap.xml\n"
        )
    root = ET.parse(os.path.join(temp_dir, "sitemap.xml")).getroot()
    location = root.find(
        f"{{{SITEMAP_NAMESPACE}}}url/{{{SITEMAP_NAMESPACE}}}loc"
    )
    assert location.text == "https://example.com/tor-metrics/"


def test_noindex_is_preserved_across_multiple_robots_tags(temp_dir):
    pages = {
        "index.html": (
            '<meta name="robots" content="noindex, follow">'
            '<meta name="robots" content="index, follow">'
            '<link rel="canonical" href="https://metrics.1aeo.com/">'
        ),
        "top500.html": (
            '<link rel="canonical" href="https://metrics.1aeo.com/top500">'
        ),
    }
    for relative, head in pages.items():
        destination = os.path.join(temp_dir, relative)
        with open(destination, "w", encoding="utf-8") as handle:
            handle.write(
                f"<!doctype html><html><head>{head}</head><body></body></html>"
            )

    stats = generate_search_discovery(temp_dir, "https://metrics.1aeo.com")

    assert stats["noindex_count"] == 1
    assert stats["url_count"] == 1
    root = ET.parse(os.path.join(temp_dir, "sitemap.xml")).getroot()
    locations = [
        node.text
        for node in root.findall(
            f"{{{SITEMAP_NAMESPACE}}}url/{{{SITEMAP_NAMESPACE}}}loc"
        )
    ]
    assert locations == ["https://metrics.1aeo.com/top500"]


def test_root_relative_base_does_not_publish_a_sitemap(temp_dir):
    """A subdirectory prefix is not an absolute sitemap origin.

    Sitemap loc values must be absolute public URLs. ``/tor-metrics`` still
    prefixes canonical links, but it must not start a public sitemap.
    """
    for filename in ("robots.txt", "sitemap.xml"):
        with open(os.path.join(temp_dir, filename), "w", encoding="utf-8") as handle:
            handle.write("stale production content")
    with open(os.path.join(temp_dir, "index.html"), "w", encoding="utf-8") as handle:
        handle.write(
            "<!doctype html><html><head>"
            '<link rel="canonical" href="/tor-metrics/">'
            "</head><body></body></html>"
        )

    assert generate_search_discovery(temp_dir, "/tor-metrics") == {
        "generated": False,
        "url_count": 0,
        "sitemap_count": 0,
        "html_count": 0,
        "noindex_count": 0,
    }
    assert not os.path.exists(os.path.join(temp_dir, "robots.txt"))
    assert not os.path.exists(os.path.join(temp_dir, "sitemap.xml"))


def test_local_build_skips_public_discovery_files(temp_dir):
    for filename in ("robots.txt", "sitemap.xml", "sitemap-1.xml"):
        with open(os.path.join(temp_dir, filename), "w", encoding="utf-8") as handle:
            handle.write("stale production content")

    assert generate_search_discovery(temp_dir, "") == {
        "generated": False,
        "url_count": 0,
        "sitemap_count": 0,
        "html_count": 0,
        "noindex_count": 0,
    }
    assert not os.path.exists(os.path.join(temp_dir, "robots.txt"))
    assert not os.path.exists(os.path.join(temp_dir, "sitemap.xml"))
    assert not os.path.exists(os.path.join(temp_dir, "sitemap-1.xml"))


def test_long_nested_routes_are_sharded_before_byte_limit():
    urls = [
        "https://metrics.1aeo.com/" + "nested-route/" * 20 + str(index)
        for index in range(6)
    ]
    two_url_size = len(_serialize_xml(_urlset(urls[:2])))

    groups = _pack_sitemap_urls(urls, max_urls=50_000, max_bytes=two_url_size)

    assert len(groups) == 3
    assert [len(group) for group in groups] == [2, 2, 2]
    assert all(
        len(_serialize_xml(_urlset(group))) <= two_url_size
        for group in groups
    )


@pytest.mark.parametrize('failure', ['sitemap-2.xml', 'sitemap.xml'])
def test_old_referenced_shards_survive_failed_replacement(tmp_path, monkeypatch, failure):
    pack = search_discovery._pack_sitemap_urls
    monkeypatch.setattr(search_discovery, '_pack_sitemap_urls', lambda urls: pack(urls, max_urls=2))
    for number in range(5):
        (tmp_path / f'page-{number}.html').write_text(
            f'<html><head><link rel="canonical" href="https://metrics.example/page-{number}"></head></html>',
            encoding='utf-8',
        )
    generate_search_discovery(tmp_path, 'https://metrics.example')
    old_index = (tmp_path / 'sitemap.xml').read_bytes()
    old_last_shard = (tmp_path / 'sitemap-3.xml').read_bytes()
    for number in (3, 4):
        (tmp_path / f'page-{number}.html').unlink()
    write_xml = search_discovery._write_xml

    def fail_publication(root, destination, output_root):
        if Path(destination).name == failure:
            raise OSError('disk full')
        return write_xml(root, destination, output_root)

    monkeypatch.setattr(search_discovery, '_write_xml', fail_publication)
    with pytest.raises(OSError, match='disk full'):
        generate_search_discovery(tmp_path, 'https://metrics.example')
    assert (tmp_path / 'sitemap.xml').read_bytes() == old_index
    assert (tmp_path / 'sitemap-3.xml').read_bytes() == old_last_shard
    assert (tmp_path / 'sitemap-2.xml').is_file()

    monkeypatch.setattr(search_discovery, '_write_xml', write_xml)
    stats = generate_search_discovery(tmp_path, 'https://metrics.example')
    assert stats['sitemap_count'] == 2
    assert not (tmp_path / 'sitemap-3.xml').exists()
    assert sorted(path.name for path in tmp_path.glob('sitemap-*.xml')) == ['sitemap-1.xml', 'sitemap-2.xml']


def test_single_sitemap_transition_prunes_shards_only_after_publication(tmp_path, monkeypatch):
    pack = search_discovery._pack_sitemap_urls
    monkeypatch.setattr(search_discovery, '_pack_sitemap_urls', lambda urls: pack(urls, max_urls=1))
    for number in range(2):
        (tmp_path / f'page-{number}.html').write_text(
            f'<html><head><link rel="canonical" href="https://metrics.example/page-{number}"></head></html>',
            encoding='utf-8',
        )
    generate_search_discovery(tmp_path, 'https://metrics.example')
    old_index = (tmp_path / 'sitemap.xml').read_bytes()
    (tmp_path / 'page-1.html').unlink()
    write_xml = search_discovery._write_xml
    def fail_publication(*args):
        raise OSError('disk full')
    monkeypatch.setattr(search_discovery, '_write_xml', fail_publication)
    with pytest.raises(OSError, match='disk full'):
        generate_search_discovery(tmp_path, 'https://metrics.example')
    assert (tmp_path / 'sitemap.xml').read_bytes() == old_index
    assert len(list(tmp_path.glob('sitemap-*.xml'))) == 2
    monkeypatch.setattr(search_discovery, '_write_xml', write_xml)
    assert generate_search_discovery(tmp_path, 'https://metrics.example')['sitemap_count'] == 1
    assert list(tmp_path.glob('sitemap-*.xml')) == []


@pytest.mark.parametrize(
    "base_url",
    [
        "http://metrics.1aeo.com",
        "https://user:pass@metrics.1aeo.com",
        "https://metrics.1aeo.com?preview=1",
    ],
)
def test_non_public_base_urls_are_rejected_or_skipped(temp_dir, base_url):
    if base_url.startswith("http://"):
        assert generate_search_discovery(temp_dir, base_url)["generated"] is False
    else:
        with pytest.raises(ValueError):
            generate_search_discovery(temp_dir, base_url)


def _page(root, relative, head_padding=0, canonical="https://metrics.1aeo.com/x/"):
    destination = os.path.join(root, relative)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    with open(destination, "w", encoding="utf-8") as handle:
        handle.write(
            "<!doctype html><html><head>"
            f'<link rel="canonical" href="{canonical}">'
            f"<meta name=\"description\" content=\"{'x' * head_padding}\">"
            "</HEAD><body>" + "y" * 300_000 + "</body></html>"
        )


@pytest.mark.parametrize("padding", [
    0,
    search_discovery._HEAD_PROBE_CHARS - 100,  # </HEAD> straddles the probe
    search_discovery._HEAD_PROBE_CHARS + 5_000,
    search_discovery.MAX_HEAD_CHARS - 200,
])
def test_head_is_found_wherever_it_ends_within_the_limit(temp_dir, padding):
    _page(temp_dir, "index.html", head_padding=padding)

    urls, html_count, noindex_count = _canonical_urls_from_html(
        Path(temp_dir), "https://metrics.1aeo.com")

    assert (urls, html_count, noindex_count) == (
        ["https://metrics.1aeo.com/x/"], 1, 0)


def test_head_beyond_the_limit_is_rejected(temp_dir):
    _page(temp_dir, "index.html", head_padding=search_discovery.MAX_HEAD_CHARS)

    with pytest.raises(ValueError, match="no complete <head> within 262144 characters"):
        _canonical_urls_from_html(Path(temp_dir), "https://metrics.1aeo.com")


@pytest.mark.parametrize("padding", [0, search_discovery._HEAD_PROBE_CHARS])
def test_unicode_case_expansion_cannot_read_robots_or_canonicals_from_body(tmp_path, padding):
    # U+0130 lowercases to two code points. Indexes from str.lower() cannot
    # safely slice the original string at the closing head tag.
    page = tmp_path / "index.html"
    page.write_text(
        '<html><head><title>' + 'x' * padding + '\u0130' * 200 + '</title>'
        '<link rel="canonical" href="https://metrics.1aeo.com/">'
        '</HEAD><body><meta name="robots" content="noindex">'
        '<link rel="canonical" href="https://other.example/">'
        '</body></html>', encoding="utf-8",
    )

    assert search_discovery._head_signals(page) == (["https://metrics.1aeo.com/"], False)


def test_parallel_head_parsing_matches_sequential(temp_dir, monkeypatch):
    for index in range(12):
        _page(temp_dir, f"p{index:02d}/index.html",
              canonical=f"https://metrics.1aeo.com/p{index % 5}/")
    sequential = _canonical_urls_from_html(Path(temp_dir), "https://metrics.1aeo.com")

    monkeypatch.setattr(seo, "_PARALLEL_MIN_FILES", 2)
    parallel = _canonical_urls_from_html(Path(temp_dir), "https://metrics.1aeo.com")

    assert parallel == sequential
    assert sequential[1] == 12 and len(sequential[0]) == 5
