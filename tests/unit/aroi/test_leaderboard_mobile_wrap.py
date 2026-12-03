"""Flex-list leaderboard cells must wrap inside a hidden-overflow table.

Bootstrap's small-screen rule forces every ``.table-responsive`` cell onto
one line. These leaderboards also hide horizontal overflow, so a nowrap
cell paints over the next column and the wrapper clips the last one.
"""

import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[3] / "allium" / "static" / "css" / "aroi-leaderboards.css"

# .table-responsive > .table > tbody > tr > td { white-space: nowrap }
# inside @media (max-width: 767px). Two classes, three elements.
_BOOTSTRAP_MOBILE_CELL = (0, 2, 3)


def _specificity(selector):
    """CSS specificity as (ids, classes, elements). One selector, no commas."""
    ids = re.findall(r"#[\w-]+", selector)
    classes = re.findall(r"\.[\w-]+", selector)
    pseudos = re.findall(r":(?!:)[\w-]+", selector)
    stripped = re.sub(r"#[\w-]+|\.[\w-]+|:(?!:)[\w-]+(\([^)]*\))?", " ", selector)
    elements = re.findall(r"[a-zA-Z][\w-]*", stripped)
    return (len(ids), len(classes) + len(pseudos), len(elements))


def _rule_blocks(css):
    """Yield (selector, body) pairs. These stylesheets have no nested rules."""
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        yield match.group(1).strip(), match.group(2)


def test_flex_list_cells_outrank_bootstrap_mobile_nowrap():
    """The wrap rule beats Bootstrap, and the list column stays one line."""
    css = CSS.read_text(encoding="utf-8")
    normal = []
    nowrap = []
    for selector, body in _rule_blocks(css):
        if "aroi-flex-list" not in selector or "white-space" not in body:
            continue
        for part in selector.split(","):
            part = part.strip()
            if not re.search(r"\b(?:td|th)(?:\.[\w-]+)*$", part):
                continue
            spec = _specificity(part)
            if "white-space: normal" in body:
                normal.append((spec, part))
            if "white-space: nowrap" in body:
                nowrap.append((spec, part))

    assert normal, "flex-list cells need an explicit white-space: normal rule"
    assert all(spec > _BOOTSTRAP_MOBILE_CELL for spec, _part in normal)
    assert nowrap, "the breakdown column must stay nowrap so its list can ellipsize"
    assert all(spec > max(item[0] for item in normal) for spec, _part in nowrap)

    # overflow-wrap is not inherited, so a long operator name inside a link
    # still overflows a narrow cell unless the descendants repeat it.
    assert re.search(
        r"\.aroi-rankings-table\.aroi-flex-list td \* \{[^}]*overflow-wrap:\s*break-word",
        css,
    )
