"""Generate canonical-aware crawler discovery files for a static build."""

from html.parser import HTMLParser
from functools import partial
import os
from pathlib import Path
import re
import stat
from urllib.parse import quote, urljoin, urlsplit
import xml.etree.ElementTree as ET

from .seo import map_html_files, public_base_url as normalize_public_base_url
from .file_io_utils import atomic_file, safe_directory, safe_read


SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_URLS_PER_SITEMAP = 50_000
MAX_BYTES_PER_SITEMAP = 52_428_800
# SEO signals are head-only; bounding the read keeps discovery fast even when
# a rendered relay table is very large.
MAX_HEAD_CHARS = 262_144
# Generated heads are a few KB: read this much first, the rest only if needed
_HEAD_PROBE_CHARS = 16_384
_HEAD_END = re.compile(r"</head>", re.IGNORECASE)

ET.register_namespace("", SITEMAP_NAMESPACE)


def _public_base_url(base_url):
    """Return a normalized public HTTPS base URL, including a path prefix."""
    normalized = normalize_public_base_url(base_url)
    if normalized is None or urlsplit(normalized).scheme != "https":
        return None
    return normalized


def _route_for_html(relative_path):
    """Map a generated HTML file to its extensionless canonical route."""
    relative_path = Path(relative_path)
    if relative_path.as_posix() == "404.html":
        return None
    if relative_path.name == "index.html":
        parent = relative_path.parent.as_posix()
        route = "/" if parent == "." else f"/{parent}/"
    else:
        route = f"/{relative_path.with_suffix('').as_posix()}"
    return quote(route, safe="/-._~")


class _HeadSignalsParser(HTMLParser):
    """Extract canonical and robots directives without third-party parsers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonicals = []
        self.noindex = False

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): value for key, value in attrs if key}
        if tag.lower() == "link":
            rel_values = (attrs.get("rel") or "").lower().split()
            if "canonical" in rel_values and attrs.get("href"):
                self.canonicals.append(attrs["href"])
        elif tag.lower() == "meta":
            if (attrs.get("name") or "").lower() == "robots":
                directives = (attrs.get("content") or "").lower()
                self.noindex = self.noindex or "noindex" in directives


def _head_signals(html_path, output_root=None):
    """Return ``(canonicals, noindex)`` from a page head, or ``None`` when no
    complete ``<head>`` occurs within the first MAX_HEAD_CHARS characters."""
    output_root = os.path.abspath(output_root or os.path.dirname(os.path.abspath(html_path)))
    with safe_read(os.path.abspath(html_path), "r", root=output_root) as handle:
        head = handle.read(_HEAD_PROBE_CHARS)
        head_end = _HEAD_END.search(head)
        # Match against the original text: Unicode lowercasing can change its
        # length, and indexes in that copy could include signals from the body.
        if head_end is None:
            head += handle.read(MAX_HEAD_CHARS - len(head))
            head_end = _HEAD_END.search(head)
    if head_end is None:
        return None
    parser = _HeadSignalsParser()
    parser.feed(head[:head_end.end()])
    return parser.canonicals, parser.noindex


def _canonical_urls_from_html(output_path, base_url):
    """Collect unique, same-origin canonicals from rendered HTML heads."""
    urls = set()
    html_count = noindex_count = 0
    expected_origin = urlsplit(base_url)
    pages = []
    for html_path in sorted(output_path.rglob("*.html")):
        if not html_path.is_file():
            continue
        relative = html_path.relative_to(output_path)
        if _route_for_html(relative) is None:
            continue
        pages.append((html_path, relative))

    # Signals are consumed in page order, so the first page without one head
    # and one canonical is the one reported, as in a sequential scan.
    # ~30k heads took ~40s to parse sequentially.
    signals = map_html_files(partial(_head_signals, output_root=output_path),
                             [str(html_path) for html_path, _ in pages], 64)
    for (html_path, relative), signal in zip(pages, signals):
        if signal is None:
            raise ValueError(
                f"{relative.as_posix()} has no complete <head> within {MAX_HEAD_CHARS} characters"
            )
        canonicals, noindex = signal
        html_count += 1
        if len(canonicals) != 1:
            raise ValueError(
                f"{relative.as_posix()} must contain exactly one canonical link; "
                f"found {len(canonicals)}"
            )
        if noindex:
            noindex_count += 1
            continue

        canonical = urljoin(f"{base_url}/", canonicals[0])
        parsed = urlsplit(canonical)
        if (parsed.scheme, parsed.netloc) != (
                expected_origin.scheme, expected_origin.netloc):
            raise ValueError(
                f"{relative.as_posix()} has an off-site canonical: {canonical}"
            )
        if parsed.path.endswith(".html"):
            raise ValueError(
                f"{relative.as_posix()} has a redirecting .html canonical: "
                f"{canonical}"
            )
        urls.add(canonical)
    return sorted(urls), html_count, noindex_count


def _write_xml(root, destination, output_root):
    if Path(destination).is_symlink():
        raise OSError(f"{destination} is a symbolic link; refusing to overwrite its target")
    with atomic_file(os.path.abspath(destination), "wb", root=os.path.abspath(output_root), refuse_symlink=True) as handle:
        handle.write(_serialize_xml(root))


def _serialize_xml(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _urlset(urls):
    root = ET.Element(f"{{{SITEMAP_NAMESPACE}}}urlset")
    for url in urls:
        entry = ET.SubElement(root, f"{{{SITEMAP_NAMESPACE}}}url")
        ET.SubElement(entry, f"{{{SITEMAP_NAMESPACE}}}loc").text = url
    return root


def _pack_sitemap_urls(
        urls,
        max_urls=MAX_URLS_PER_SITEMAP,
        max_bytes=MAX_BYTES_PER_SITEMAP):
    """Pack URLs without exceeding either sitemap protocol limit."""
    sentinel = "x"
    one_entry_size = len(_serialize_xml(_urlset([sentinel])))
    added_entry_size = (
        len(_serialize_xml(_urlset([sentinel, sentinel]))) - one_entry_size
    )
    base_size = one_entry_size - added_entry_size
    groups = []
    current = []
    current_size = base_size

    for url in urls:
        entry_size = len(_serialize_xml(_urlset([url]))) - base_size
        if base_size + entry_size > max_bytes:
            raise ValueError(f"sitemap URL is too large to serialize: {url}")
        if current and (
                len(current) >= max_urls
                or current_size + entry_size > max_bytes):
            groups.append(current)
            current = []
            current_size = base_size
        current.append(url)
        current_size += entry_size

    if current:
        groups.append(current)
    return groups


def _remove_old_shards(output_path, keep=()):
    keep = set(keep)
    try:
        with safe_directory(os.path.abspath(output_path), root=os.path.abspath(output_path)) as directory_fd:
            for name in directory_fd.listdir():
                if name in keep:
                    continue
                if not (name.startswith("sitemap-") and name.endswith(".xml") and name[8:-4].isdigit()):
                    continue
                try:
                    mode = directory_fd.stat(name, follow_symlinks=False).st_mode
                    if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                        directory_fd.unlink(name)
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        pass


def _remove_search_discovery(output_path) -> None:
    """Remove generated crawler files that are invalid for a local build."""
    try:
        with safe_directory(os.path.abspath(output_path), root=os.path.abspath(output_path)) as directory_fd:
            for filename in ("robots.txt", "sitemap.xml"):
                try:
                    mode = directory_fd.stat(filename, follow_symlinks=False).st_mode
                    if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                        directory_fd.unlink(filename)
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        pass
    _remove_old_shards(output_path)


def generate_search_discovery(output_dir, base_url):
    """Write production robots and sitemap files.

    Local builds without an absolute HTTPS base URL are intentionally skipped,
    since sitemap ``loc`` values must be absolute public URLs.
    """
    output_path = Path(output_dir)
    public_base_url = _public_base_url(base_url)
    if public_base_url is None:
        _remove_search_discovery(output_path)
        return {
            "generated": False,
            "url_count": 0,
            "sitemap_count": 0,
            "html_count": 0,
            "noindex_count": 0,
        }

    output_path.mkdir(parents=True, exist_ok=True)
    urls, html_count, noindex_count = _canonical_urls_from_html(
        output_path, public_base_url
    )
    if not urls:
        raise ValueError("cannot generate a sitemap without indexable canonical URLs")

    sitemap_path = output_path / "sitemap.xml"
    url_groups = _pack_sitemap_urls(urls)
    current_shards = []
    if len(url_groups) == 1:
        _write_xml(_urlset(url_groups[0]), sitemap_path, output_path)
        sitemap_count = 1
    else:
        sitemap_count = 0
        sitemap_index = ET.Element(f"{{{SITEMAP_NAMESPACE}}}sitemapindex")
        for shard_urls in url_groups:
            sitemap_count += 1
            shard_name = f"sitemap-{sitemap_count}.xml"
            _write_xml(_urlset(shard_urls), output_path / shard_name, output_path)
            current_shards.append(shard_name)
            entry = ET.SubElement(
                sitemap_index, f"{{{SITEMAP_NAMESPACE}}}sitemap")
            ET.SubElement(
                entry, f"{{{SITEMAP_NAMESPACE}}}loc"
            ).text = f"{public_base_url}/{shard_name}"
        _write_xml(sitemap_index, sitemap_path, output_path)

    # The previous index may still reference old shards until its replacement
    # is published. Prune only after every new shard and the index succeeded.
    _remove_old_shards(output_path, keep=current_shards)

    robots = (
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {public_base_url}/sitemap.xml\n"
    )
    robots_path = output_path / "robots.txt"
    if robots_path.is_symlink():
        raise OSError(f"{robots_path} is a symbolic link; refusing to overwrite its target")
    with atomic_file(os.path.abspath(robots_path), root=os.path.abspath(output_path), refuse_symlink=True) as handle:
        handle.write(robots)
    return {
        "generated": True,
        "url_count": len(urls),
        "sitemap_count": sitemap_count,
        "html_count": html_count,
        "noindex_count": noindex_count,
    }
