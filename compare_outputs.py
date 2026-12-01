#!/usr/bin/env python3
"""
Fast parallel comparison of baseline vs after allium site output.

Workflow:
  1. Before change: python3 allium/allium.py --out allium/www_baseline --apis all
  2. Make code changes
  3. After change:  python3 allium/allium.py --out allium/www_after --apis all
  4. Compare:       python3 compare_outputs.py

Optimized for ~21k file pairs:
  - ProcessPoolExecutor across all CPUs (3.8x measured speedup)
  - Early exit for byte-identical files (skip regex entirely)
  - Single combined regex instead of 8 separate passes
  - Binary files compared byte-for-byte

Exit codes:
  0 = no real content differences (timestamp-only changes are expected)
  1 = real content differences or file additions/removals detected
  2 = usage error or incomplete inventory (missing, empty, or unreadable directories)
"""

import argparse
import difflib
import os
import re
import stat
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from allium.lib.file_io_utils import safe_read


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# File extensions treated as binary — never normalize their content
BINARY_EXTENSIONS = frozenset({
    '.png', '.jpg', '.jpeg', '.gif', '.ico', '.svg',
    '.woff', '.woff2', '.ttf', '.eot',
})

# Text files that should never contain volatile timestamps — any byte
# difference is a real content change, no normalization needed
DIRECT_COMPARE_EXTENSIONS = frozenset({
    '.css', '.js', '.json', '.xml', '.txt',
})

# Output directory prefix → human-readable label for report breakdown
PAGE_TYPE_MAP = {
    'relay': 'relay pages',
    'contact': 'contact pages',
    'as': 'AS pages',
    'country': 'country pages',
    'family': 'family pages',
    'flag': 'flag pages',
    'platform': 'platform pages',
    'first_seen': 'first_seen pages',
    'misc': 'misc pages',
    'static': 'static files',
}

# Single compiled regex matching ALL volatile patterns in one pass.
# Order matters: longer/more-specific patterns first to avoid partial matches.
#
# Validated against real allium output (22,169 files). These patterns cover:
#   - skeleton.html footer: "on Fri, 27 Feb 2026 09:08:02 GMT" (RFC 2822)
#   - relay-list.html header: "Last updated: ..."
#   - relay-info.html: "Last fetch was at Fri, 27 Feb 2026 09:08:02 GMT."
#   - relay-info.html: elapsed time "3w 2d 5h 17m ago"
#   - macros.html: "Validation data last updated: ..."
#   - collector: "fetched 2026-02-21 06:55:20"
#   - ISO datetimes: "2026-02-21 06:55:20"
VOLATILE_RE = re.compile(
    r'Last fetch was at (?:'
    r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{1,2} '
    r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) '
    r'\d{4} \d{2}:\d{2}:\d{2} (?:GMT|UTC)(?!\w)'
    r'|\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'
    r')'
    r'|fetched \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'
    r'|\d+ (?:second|minute|hour|day|week|month|year)s?\s*ago'  # "5 days ago"
    # Bare 1m/6m tokens are chart filenames, fragments and IDs, not elapsed time.
    # Producers emit at most three units; a five-unit bound also keeps failed matches linear.
    r'|(?<!\w)\d+(?:mo|[ywdhms])(?:\s+\d+(?:mo|[ywdhms])){0,4}\s+ago(?!\w)'
    r'|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} \d{2}:\d{2}:\d{2} (?:GMT|UTC)(?!\w)'  # RFC 2822 date
    r'|\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'           # ISO datetime
    r'|\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC'             # AROI validation time (minute precision)
    r'|aeo1_generation_timestamp_seconds \d+'          # Prometheus metrics generation epoch
)


# ---------------------------------------------------------------------------
# Worker function — runs in subprocess via ProcessPoolExecutor
# ---------------------------------------------------------------------------

def classify_file(args):
    """
    Classify a single file pair as identical / timestamp_only / content_diff.

    Runs in a worker process. Receives and returns only picklable primitives
    to minimize IPC overhead.

    Performance: uses line-level selective normalization — only the ~5-20 lines
    that actually differ get regex treatment, not the full file (31x faster on
    typical 124KB relay pages: 0.5ms vs 13.8ms).

    Returns:
        (category, rel_path) where category is one of:
        'identical', 'timestamp_only', 'content_diff', 'error'
    """
    rel_path, baseline_path, after_path = args[:3]
    baseline_root, after_root = args[3:] if len(args) == 5 else (None, None)
    ext = os.path.splitext(rel_path)[1].lower()

    # Compare bytes first, including images and undecodable assets. Equal sizes
    # alone cannot establish that chart pixels or other binary content match.
    try:
        baseline_bytes = _read_bytes(baseline_path, baseline_root)
        after_bytes = _read_bytes(after_path, after_root)
    except OSError:
        return ('error', rel_path)

    # Fast path: raw content byte-identical — no regex needed
    if baseline_bytes == after_bytes:
        return ('identical', rel_path)

    if ext in BINARY_EXTENSIONS or ext in DIRECT_COMPARE_EXTENSIONS:
        return ('content_diff', rel_path)
    try:
        baseline_text = baseline_bytes.decode('utf-8')
        after_text = after_bytes.decode('utf-8')
    except UnicodeDecodeError:
        return ('content_diff', rel_path)

    # HTML files: selective line-level normalization.
    # Only normalize lines that actually differ (typically ~5-20 out of ~2500).
    baseline_lines = baseline_text.splitlines(keepends=True)
    after_lines = after_text.splitlines(keepends=True)

    if len(baseline_lines) != len(after_lines):
        return ('content_diff', rel_path)

    # Same line count (verified above): only normalize the lines that differ
    for b_line, a_line in zip(baseline_lines, after_lines):
        if b_line != a_line:
            # A volatile pattern may consume CR or an entire line, so check
            # separators before normalization can hide their byte differences.
            if _line_ending(b_line) != _line_ending(a_line):
                return ('content_diff', rel_path)
            if VOLATILE_RE.split(b_line) != VOLATILE_RE.split(a_line):
                return ('content_diff', rel_path)

    return ('timestamp_only', rel_path)


# ---------------------------------------------------------------------------
# File inventory
# ---------------------------------------------------------------------------

def get_files(directory):
    """Walk directory and return {relative_path: absolute_path} mapping."""
    def unreadable(error):
        raise error

    real_root = os.path.realpath(directory)
    files = {}
    for root, directories, filenames in os.walk(directory, onerror=unreadable):
        for name in directories:
            path = os.path.join(root, name)
            rel_dir = os.path.relpath(path, directory)
            if (os.path.islink(path)
                    or os.path.normcase(os.path.realpath(path))
                    != os.path.normcase(os.path.join(real_root, rel_dir))):
                raise OSError(f"cannot inventory nested directory symlink or junction: {path}")
        for fname in filenames:
            full = os.path.join(root, fname)
            if not stat.S_ISREG(os.lstat(full).st_mode):
                raise OSError(f"cannot compare non-regular output file: {full}")
            rel = os.path.relpath(full, directory)
            files[rel] = full
    return files


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_bytes(path, root=None):
    """Read regular files only; symlinks and FIFOs must not escape or block a worker."""
    if root is not None:
        with safe_read(path, root=root) as handle:
            return handle.read()

    def opener(name, flags):
        nofollow = getattr(os, 'O_NOFOLLOW', 0)
        before = None if nofollow else os.lstat(name)
        if before is not None and not stat.S_ISREG(before.st_mode):
            raise OSError(f"cannot compare non-regular output file: {name}")
        descriptor = os.open(name, flags | nofollow | getattr(os, 'O_NONBLOCK', 0))
        if before is not None:
            # Without O_NOFOLLOW, verify the opened inode and the path again
            # before reading, so a link swapped in after lstat cannot escape.
            try:
                after = os.lstat(name)
                if (not stat.S_ISREG(after.st_mode)
                        or not os.path.samestat(before, os.fstat(descriptor))
                        or not os.path.samestat(before, after)):
                    raise OSError(f"output file changed while opening: {name}")
            except BaseException:
                os.close(descriptor)
                raise
        return descriptor

    with open(path, 'rb', opener=opener) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"cannot compare non-regular output file: {path}")
        return handle.read()


def _read_text(path, root=None):
    """Read UTF-8 lines without discarding their original newline separators."""
    return _read_bytes(path, root).decode('utf-8').splitlines(keepends=True)


def _normalize_lines(lines):
    """Replace volatile content with [VOLATILE] placeholder in each line."""
    return [VOLATILE_RE.sub('[VOLATILE]', line) for line in lines]


def _line_ending(line):
    """Return the separator retained by splitlines, or the missing final newline."""
    if line.endswith('\r\n'):
        return 'CRLF'
    if line.endswith('\n'):
        return 'LF'
    if line.endswith('\r'):
        return 'CR'
    if line and line[-1] in '\v\f\x1c\x1d\x1e\x85\u2028\u2029':
        return repr(line[-1])
    return 'no final newline'


# ---------------------------------------------------------------------------
# Diff display
# ---------------------------------------------------------------------------

def show_diffs(diff_files, baseline_files, after_files, max_lines, baseline_root=None, after_root=None):
    """Show normalized unified diffs for files with real content changes."""
    print("=" * 60)
    print("CONTENT DIFFS (normalized — timestamps replaced with [VOLATILE])")
    print("=" * 60)

    for fp in diff_files:
        bp = baseline_files.get(fp)
        ap = after_files.get(fp)
        if not bp or not ap:
            continue

        print(f"\n--- {fp} ---")
        ext = os.path.splitext(fp)[1].lower()
        if ext in BINARY_EXTENSIONS:
            print("Binary content differs; no text diff displayed.")
            continue

        try:
            baseline_lines = _read_text(bp, baseline_root)
            after_lines = _read_text(ap, after_root)
        except UnicodeDecodeError:
            print("Non-UTF-8 content differs; no text diff displayed.")
            continue
        except OSError as e:
            print(f"ERROR: {e}")
            continue

        if any(re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', line)
               for lines in (baseline_lines, after_lines) for line in lines):
            print("Binary control characters in content; no text diff displayed.")
            continue

        before_endings = [_line_ending(line) for line in baseline_lines]
        after_endings = [_line_ending(line) for line in after_lines]
        if before_endings != after_endings:
            print(f"Line endings differ: baseline {dict(Counter(before_endings))}; "
                  f"after {dict(Counter(after_endings))}")

        bl_norm, al_norm = baseline_lines, after_lines
        if ext not in DIRECT_COMPARE_EXTENSIONS:
            bl_norm, al_norm = _normalize_lines(baseline_lines), _normalize_lines(after_lines)
        diff = list(difflib.unified_diff(
            bl_norm, al_norm,
            fromfile=f'baseline/{fp}',
            tofile=f'after/{fp}',
            lineterm='',
        ))

        if diff:
            for line in diff[:max_lines]:
                # A minified JSON/HTML line can be megabytes long even with --diff-lines 1.
                line = line.rstrip('\r\n')
                print(line[:1000] + (' ... [line truncated]' if len(line) > 1000 else ''))
            if len(diff) > max_lines:
                print(f"  ... ({len(diff) - max_lines} more diff lines)")
        else:
            print("No normalized text diff remains; file bytes differed during classification.")


# ---------------------------------------------------------------------------
# Categorization
# ---------------------------------------------------------------------------

def categorize_diffs(diff_files):
    """Group diff files by page type for the summary breakdown."""
    categories = {}
    for fp in diff_files:
        first = fp.split('/')[0] if '/' in fp else ''
        cat = PAGE_TYPE_MAP.get(first, 'root pages')
        categories.setdefault(cat, []).append(fp)
    return categories


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def print_report(args, results, only_baseline, only_after, common,
                 baseline_files, after_files, t0, t1, t2):
    """Print categorized comparison report with optional unified diffs."""
    t3 = time.time()

    # Header
    print("=" * 60)
    print("ALLIUM OUTPUT COMPARISON REPORT")
    print("=" * 60)
    print(f"Baseline: {args.baseline}")
    print(f"After:    {args.after}")
    print(f"Workers:  {args.workers}")
    print()

    # File counts
    print(f"Common files:        {len(common):>6}")
    print(f"  Identical:         {len(results['identical']):>6}")
    print(f"  Timestamp only:    {len(results['timestamp_only']):>6}")
    print(f"  Content diffs:     {len(results['content_diff']):>6}")
    if results['error']:
        print(f"  Errors:            {len(results['error']):>6}")
    print(f"Only in baseline:    {len(only_baseline):>6}")
    print(f"Only in after:       {len(only_after):>6}")
    print()

    # Content diff breakdown by page type
    if results['content_diff']:
        categories = categorize_diffs(results['content_diff'])
        print("Content diff breakdown:")
        for cat, files in sorted(categories.items()):
            print(f"  {cat}: {len(files)}")
        print()

    # Added, removed, and unreadable paths all need an actionable filename.
    for label, files in [
        ('FILES ONLY IN BASELINE', only_baseline),
        ('FILES ONLY IN AFTER', only_after),
        ('UNREADABLE FILES', results['error']),
    ]:
        if files:
            print(f"{label} ({len(files)}):")
            for path in files[:20]:
                print(f"  - {path}")
            if len(files) > 20:
                print(f"  ... and {len(files) - 20} more")
            print()

    # Unified diffs for content changes (unless --quiet)
    if results['content_diff'] and not args.quiet:
        show_diffs(
            results['content_diff'][:args.max_diffs],
            baseline_files, after_files, args.diff_lines,
            args.baseline, args.after,
        )

    # Timing
    print()
    print("-" * 60)
    elapsed = time.time() - t0
    print(
        f"Inventory: {t1 - t0:.2f}s | "
        f"Classify: {t2 - t1:.2f}s | "
        f"Report: {time.time() - t3:.2f}s | "
        f"Total: {elapsed:.2f}s"
    )

    # Verdict
    total_issues = sum(len(files) for files in (
        results['content_diff'], results['error'], only_baseline, only_after,
    ))
    if not total_issues:
        print("PASS - No real content differences found")
    else:
        print(f"REVIEW NEEDED - {total_issues} file(s) with differences or read errors")
    return total_issues


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description='Fast parallel comparison of baseline vs after allium output.',
        epilog=(
            'Workflow:\n'
            '  1. python3 allium/allium.py --out allium/www_baseline --apis all\n'
            '  2. (make code changes)\n'
            '  3. python3 allium/allium.py --out allium/www_after --apis all\n'
            '  4. python3 compare_outputs.py\n'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        '--baseline', default='allium/www_baseline',
        help='Baseline output directory (default: allium/www_baseline)',
    )
    parser.add_argument(
        '--after', default='allium/www_after',
        help='After-change output directory (default: allium/www_after)',
    )
    parser.add_argument(
        '--workers', type=int, default=max(1, os.cpu_count() or 4),
        help=f'Parallel workers (default: {max(1, os.cpu_count() or 4)} = all CPUs)',
    )
    parser.add_argument(
        '--diff-lines', type=int, default=50,
        help='Max unified diff lines to show per file (default: 50)',
    )
    parser.add_argument(
        '--max-diffs', type=int, default=50,
        help='Max files to show full diffs for (default: 50)',
    )
    parser.add_argument(
        '-q', '--quiet', action='store_true',
        help='Summary only — suppress unified diff output',
    )
    args = parser.parse_args()

    # Validate directories exist
    for label, path in [('Baseline', args.baseline), ('After', args.after)]:
        if not os.path.isdir(path):
            print(f"Error: {label} directory not found: {path}")
            print(f"Run allium first:  python3 allium/allium.py --out {path} --apis all")
            sys.exit(2)

    t0 = time.time()

    # Phase 1: Inventory — walk both dirs, build file lists
    try:
        baseline_files = get_files(args.baseline)
        after_files = get_files(args.after)
    except OSError as error:
        print(f"Error: could not inventory output files: {error}")
        sys.exit(2)
    for label, files in [('Baseline', baseline_files), ('After', after_files)]:
        if not files:
            print(f"Error: {label} output contains no files; generate the site before comparing")
            sys.exit(2)

    baseline_keys = baseline_files.keys()
    after_keys = after_files.keys()
    only_baseline = sorted(baseline_keys - after_keys)
    only_after = sorted(after_keys - baseline_keys)
    common = sorted(baseline_keys & after_keys)
    t1 = time.time()

    # Phase 2: Parallel classify — distribute file pairs across workers
    work_items = (
        (fp, baseline_files[fp], after_files[fp], args.baseline, args.after)
        for fp in common
    )

    results = {
        'identical': [],
        'timestamp_only': [],
        'content_diff': [],
        'error': [],
    }

    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for category, rel_path in pool.map(
            classify_file, work_items, chunksize=200
        ):
            results[category].append(rel_path)
    t2 = time.time()

    # Phase 3: Report — summary, diffs, timing, verdict
    total_issues = print_report(
        args, results, only_baseline, only_after, common,
        baseline_files, after_files, t0, t1, t2,
    )

    # Exit code: 0 = clean, 1 = real diffs, 2 = usage error (above)
    sys.exit(1 if total_issues else 0)


if __name__ == '__main__':
    main()
