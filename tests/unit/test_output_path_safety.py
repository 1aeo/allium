"""Generated output must not delete or overwrite files through destination links."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from allium.lib.page_writer import _cleanup_vanity_sort_files, _render_contact_variants, _write_html, write_misc
from allium.lib.site_generator import _sync_static_files, generate_site
from allium.lib.search_index import generate_search_index
from allium.lib.search_discovery import generate_search_discovery
from allium.lib.seo import rewrite_internal_html_links


@pytest.mark.parametrize("validated", [False, True])
def test_active_vanity_directory_symlink_is_not_followed(tmp_path, validated):
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "index.html"
    original.write_text("unrelated page", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    (output / "example.org").symlink_to(outside, target_is_directory=True)
    contact = output / "contact"
    contact.mkdir()
    relay_set = SimpleNamespace(base_url="https://metrics.example", chart_writer=None)

    with pytest.raises(OSError, match="symbolic link"):
        _render_contact_variants(Mock(), relay_set, {}, str(contact), {
            "aroi_domain": "example.org", "is_validated_aroi": validated,
        }, str(output))

    assert original.read_text(encoding="utf-8") == "unrelated page"
    assert (output / "example.org").is_symlink()


def test_vanity_cleanup_refuses_a_dangling_directory_symlink(tmp_path):
    linked = tmp_path / "example.org"
    linked.symlink_to(tmp_path / "missing", target_is_directory=True)
    with pytest.raises(OSError, match="symbolic link"):
        _cleanup_vanity_sort_files(str(linked))
    assert linked.is_symlink()


@pytest.mark.parametrize("link_kind", ["root", "directory", "file", "dangling_file"])
def test_static_sync_does_not_follow_destination_symlinks(tmp_path, link_kind):
    src = tmp_path / "src"
    (src / "css").mkdir(parents=True)
    (src / "css" / "style.css").write_text("generated", encoding="utf-8")
    outside = tmp_path / "outside"
    (outside / "css").mkdir(parents=True)
    original = outside / "css" / "style.css"
    original.write_text("user data", encoding="utf-8")
    dst = tmp_path / "dst"
    if link_kind == "root":
        dst.symlink_to(outside, target_is_directory=True)
    elif link_kind == "directory":
        dst.mkdir()
        (dst / "css").symlink_to(outside / "css", target_is_directory=True)
    else:
        (dst / "css").mkdir(parents=True)
        target = original if link_kind == "file" else outside / "new.css"
        (dst / "css" / "style.css").symlink_to(target)

    with pytest.raises(OSError, match="symbolic link"):
        _sync_static_files(str(src), str(dst))

    assert original.read_text(encoding="utf-8") == "user data"
    assert not (outside / "new.css").exists()


def test_explicit_output_root_symlink_can_contain_normal_static_output(tmp_path):
    actual = tmp_path / "actual-output"
    actual.mkdir()
    output = tmp_path / "selected-output"
    output.symlink_to(actual, target_is_directory=True)
    src = tmp_path / "source"
    src.mkdir()
    (src / "style.css").write_text("generated", encoding="utf-8")

    assert _sync_static_files(str(src), str(output / "static")) == (1, 0)
    assert (actual / "static" / "style.css").read_text(encoding="utf-8") == "generated"


def test_html_writer_refuses_a_destination_file_symlink(tmp_path):
    outside = tmp_path / "outside.html"
    outside.write_text("user data", encoding="utf-8")
    output = tmp_path / "index.html"
    output.symlink_to(outside)
    with pytest.raises(OSError, match="symbolic link"):
        _write_html(output, "generated", tmp_path)
    assert outside.read_text(encoding="utf-8") == "user data"


def test_misc_directory_symlink_is_rejected_before_generation_or_cleanup(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    page = outside / "all-page-2.html"
    page.write_text("user data", encoding="utf-8")
    (output / "misc").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match="symbolic link"):
        generate_site(None, SimpleNamespace(output_dir=str(output)), Mock())
    assert page.read_text(encoding="utf-8") == "user data"


def test_direct_misc_writer_refuses_nested_directory_symlink(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (output / "misc").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match="symbolic link"):
        write_misc(SimpleNamespace(output_dir=str(output)), "all.html", "misc/all.html")
    assert not (outside / "all.html").exists()


def test_search_index_does_not_follow_a_preexisting_temporary_symlink(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("user data", encoding="utf-8")
    (tmp_path / "search-index.json.tmp").symlink_to(outside)
    output = tmp_path / "search-index.json"
    generate_search_index({"relays": [], "sorted": {}}, str(output))
    assert output.is_file()
    assert outside.read_text(encoding="utf-8") == "user data"


@pytest.mark.parametrize("filename", ["sitemap.xml", "robots.txt"])
def test_discovery_writer_refuses_destination_file_symlinks(tmp_path, filename):
    outside = tmp_path / "user-data"
    outside.write_text("user data", encoding="utf-8")
    (tmp_path / filename).symlink_to(outside)
    (tmp_path / "index.html").write_text(
        '<html><head><link rel="canonical" href="https://metrics.example/"></head></html>',
        encoding="utf-8",
    )
    with pytest.raises(OSError, match="symbolic link"):
        generate_search_discovery(tmp_path, "https://metrics.example")
    assert outside.read_text(encoding="utf-8") == "user data"


def test_preexisting_html_symlink_cannot_rewrite_unrelated_files(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    outside = tmp_path / "outside.html"
    original = '<a href="private.html">private report</a>'
    outside.write_text(original, encoding="utf-8")
    (output / "stray.html").symlink_to(outside)

    with pytest.raises(OSError, match="symbolic link"):
        rewrite_internal_html_links(output)

    assert outside.read_text(encoding="utf-8") == original


def test_preexisting_html_under_selected_root_link_can_be_rewritten(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "index.html").write_text('<a href="page.html">page</a>', encoding="utf-8")
    selected = tmp_path / "selected"
    selected.symlink_to(actual, target_is_directory=True)

    rewrite_internal_html_links(selected)

    assert (actual / "index.html").read_text(encoding="utf-8") == '<a href="page">page</a>'
