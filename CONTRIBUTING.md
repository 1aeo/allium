# Contributing to Allium

Thank you for your interest in contributing to Allium! This guide explains how to set up your development environment and contribute to the project.

## Quick Developer Setup

For contributors who want to run tests and use development tools:

```bash
# Clone the repository
git clone https://github.com/1aeo/allium.git
cd allium

# Developer setup with testing dependencies
curl -sSL https://raw.githubusercontent.com/1aeo/allium/master/setup.sh | bash -s -- --dev
```

**Or manually:**

```bash
# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install development dependencies (includes all testing tools)
pip install -r config/requirements-dev.txt

# Run allium (fast local build)
python3 allium/allium.py --progress --no-pressure-history
```

## Dependency Structure

### Production Dependencies (`config/requirements.txt`)
- **Jinja2 ≥2.11.2** - Template engine
- **cairocffi ≥1.2.0, numpy ≥1.17** - PNG history charts (plus the cairo library and DejaVu Sans from the system, see README Requirements)
- **zlib-ng ≥0.4.0** - optional, ~4x faster PNG deflate

### Development Dependencies (`config/requirements-dev.txt`)
- **pytest ≥6.0.0** - Unit testing framework
- **pytest-cov ≥2.10.0** - Coverage reporting
- **pytest-timeout ≥2.0.0** - Test execution timeouts
- **flake8 ≥3.8.0** - Code style checker
- **bandit ≥1.7.0** - Security vulnerability scanner
- **safety ≥1.10.0** - Dependency vulnerability checker
- **djlint ≥1.0.0** - HTML/template linter
- **memory-profiler ≥0.60.0** - Memory usage profiling

### Adding a dependency

1. Add it to `config/requirements.txt`.
2. File it in `allium/lib/optional_deps.py`: `REQUIRED` (allium does not start without it), `SPEEDUPS` (used when installed, no notice), or a `FEATURES` entry with every key the `png` entry has: the module that imports it, its Debian/Ubuntu `python3-*` package, any system packages pip cannot install, and the options that build without it. `tests/unit/test_optional_deps.py` fails until steps 1 and 2 agree.
3. For a `FEATURES` entry, call `optional_deps.check()` where `allium.py` resolves that feature's options, before fetching anything, so a missing package is announced with the commands that install it. A missing `REQUIRED` package stops `allium.py` at import with Python's `No module named` error, so step 4 is where people find its install commands.
4. Name its install commands in the README's Requirements and in the comments of `config/requirements.txt`.

## Running Tests

```bash
# Activate virtual environment
source venv/bin/activate

# Run all tests
pytest

# Run with coverage
pytest --cov=. --cov-report=html

# Run specific test file
pytest tests/unit/test_optional_deps.py

# Run linting
flake8 .

# Run security scan
bandit -r .

# Check for vulnerable dependencies
safety check
```

## Development vs Production

### For Production Users (Default)
- Use `curl -sSL https://raw.githubusercontent.com/1aeo/allium/master/setup.sh | bash`
- Installs `config/requirements.txt` (Jinja2 and the PNG chart packages); prints the system packages charts still need
- Optimized for deployment and running the site generator

### For Contributors/Developers
- Use `curl -sSL https://raw.githubusercontent.com/1aeo/allium/master/setup.sh | bash -s -- --dev`
- Installs all testing and development tools
- Includes linting, security scanning, and testing frameworks

## Development Workflow

1. **Fork the repository** on GitHub
2. **Clone your fork** locally
3. **Create a feature branch**: `git checkout -b feature/your-feature`
4. **Set up development environment**: Use the developer setup above
5. **Make your changes** and add tests if applicable
6. **Run tests**: `pytest` and `flake8 .`
7. **Run output comparison** for major changes (see below)
8. **Commit your changes**: `git commit -am "Add your feature"`
9. **Push to your fork**: `git push origin feature/your-feature`
10. **Create a Pull Request** on GitHub

## Output Comparison (Major Changes)

For any change that affects HTML output (templates, data processing, page
generation), run a baseline/candidate comparison to verify nothing unexpected broke:

```bash
# 1. Generate baseline output.
#    --no-pressure-history skips the CollecTor archive backfill.
python3 allium/allium.py --out allium/www_baseline --apis all --progress --no-pressure-history

# 2. Make your code changes

# 3. Generate candidate output
python3 allium/allium.py --out allium/www_after --apis all --progress --no-pressure-history

# 4. Compare (~8 seconds for ~22k files)
python3 compare_outputs.py
```

A pressure-chart change keeps `--no-pressure-history`. Both runs need the same
cache that already contains days. An empty cache makes both runs omit the charts.

An archive-parsing change omits the flag. Move any existing
`allium/data/cache/pressure_history.json` and `pressure_descriptor_files.json`
aside, then delete them so both runs backfill. Delete them again before the
candidate run. A file the baseline writes lists its months in `processed_months`,
and the candidate run skips those months. Put the saved copies back when the
comparison is finished, and delete a file that had no copy. Each run's log
must not contain `pressure history unavailable`: that line means the run
loaded the cache and did not parse the archives. Each month under test must
log `pressure archive <month> done`. `pressure archive <month> unavailable`
or `pressure archive <month> unreadable` means that month was not parsed, and
the backfill stops there. Deleting the files removes
stored sealed days. A sealed day left in the file changes only when the new
census has more relays, and an identical diff can hide a parsing change.

The comparison tool classifies every file as:
- **Identical** — no change at all
- **Timestamp only** — only timestamps or elapsed-time strings ending in `ago` changed
- **Content diff** — real structural/content change that needs review

Files flagged as "content diff" are shown with normalized unified diffs
(timestamps stripped) so you see only meaningful changes. Review each to
confirm they match your intended code change.

Options: `--quiet` for summary only, `--max-diffs N` to limit output,
`--diff-lines N` to control diff length per file. Exit code 0 means clean,
1 means review needed.

The gate rejects empty output trees, unreadable directories, and nested directory
symlinks with exit code 2 rather than treating an incomplete inventory as a pass.
Uptime percentages, chart-period filenames and fragments, and generated-by links
are content changes; they are not discarded as timestamps. For strict regression
checks, generate both versions from the same captured inputs and clock.

The `allium/www_baseline/` and `allium/www_after/` directories are gitignored.

## Code Style

- Follow PEP 8 guidelines
- Use `flake8` for linting
- Keep lines under 127 characters
- Add docstrings for new functions and classes
- Use type hints where appropriate

## Security

- Run `bandit -r .` to check for security issues
- Use `safety check` to verify dependencies are secure
- Follow secure coding practices
- Sanitize all user inputs in templates

## Pull Request Guidelines

- Include tests for new features
- Update documentation if needed
- Ensure all CI checks pass
- Write clear commit messages
- Reference related issues in your PR description

## Reporting Issues

When reporting bugs, please include:
- Python version
- Operating system
- Steps to reproduce
- Expected vs actual behavior
- Error messages and logs

## Feature Requests

- Check existing issues first
- Explain the use case
- Provide implementation ideas if possible
- Consider backward compatibility

## Getting Help

- Open an issue for questions
- Check the documentation in `docs/`
- Review existing code for patterns and examples
