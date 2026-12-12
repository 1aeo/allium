# Security Guide

**Audience**: Contributors  
**Scope**: Security practices and guidelines

## Security Model

Allium is a static site generator with minimal attack surface:

| Threat | Mitigation |
|--------|------------|
| XSS | Jinja2 autoescape enabled globally |
| HTML Injection | Centralized escaping utilities (`lib/html_escape_utils.py`) |
| SSRF / Unsafe URLs | CLI URL scheme and `--base-url` validation (`allium.py::validate_url_arguments`) |
| Path Traversal | Output directory and sanitized path-component validation |
| Output symlink swaps | Rooted file operations pin descendant directories on supported POSIX systems |
| SQL Injection | N/A (no database) |
| CSRF | N/A (no forms/sessions) |
| Supply Chain | Few dependencies: Jinja2, plus cairocffi, numpy and (optional) zlib-ng for PNG charts |

## Security Features

- **Global autoescape**: All Jinja2 output escaped by default (`lib/page_writer.py`)
- **Centralized escaping**: `lib/html_escape_utils.py` (`safe_html_escape`, `escape_relay_fields`) for consistent sanitization
- **URL scheme and `--base-url` validation**: `allium.py::validate_url_arguments()` accepts non-empty root-relative `--base-url` prefixes (such as `/tor-metrics`) without query strings or fragments while rejecting bare `/` and scheme-relative `//...` values (including browser-normalized whitespace/backslash variants); for absolute URLs (`--onionoo-details-url`, `--onionoo-uptime-url`, `--onionoo-bandwidth-url`, `--aroi-url`, `--exit-dns-health-url`, and absolute `--base-url`), it uses `urllib.parse.urlsplit` to reject malformed URLs, missing hostnames, invalid ports, non-`http`/`https` schemes (e.g., `file://`, `ftp://`), and `--base-url` credentials, queries, or fragments
- **IP validation**: Python `ipaddress` module via `lib/ip_utils.py` for safe parsing
- **Static output**: No server-side code execution

Output writers use `lib/file_io_utils.py` for exclusive temporary files and
atomic publication. On systems with POSIX directory-descriptor support, file
creation, reads, replacement, and cleanup stay anchored to the selected output
root and reject symlink descendants, including links swapped in during a build.
An explicitly selected symlinked `--out` root remains supported.

Platforms without these descriptor operations use a checked-path fallback.
It preserves ordinary generation and rejects links found during validation,
but cannot provide the same guarantee against concurrent directory replacement.
On those platforms, only trusted processes should be able to modify the output
tree during generation.

Atomic publication protects individual file replacements. The generator still
recreates its owned relay and grouped-page trees as part of a build. Production
deployment uses a fresh staging directory and publishes only after a successful
exit and a non-empty index, as shown in the [deployment guide](../user-guide/deployment.md#quick-deploy).
This keeps a failed build separate from the published site.

## Running Security Checks

```bash
# Security scanner
bandit -r allium/

# Dependency vulnerabilities
safety check -r config/requirements.txt

# Template linter
djlint allium/templates/ --check

# All checks
bandit -r allium/ && safety check -r config/requirements.txt && djlint allium/templates/ --check
```

## Best Practices

### Python Code

```python
# DO: Use centralized escaping
from lib.html_escape_utils import safe_html_escape
escaped = safe_html_escape(user_input)

# DO: Validate IP addresses via canonical helper
from lib.ip_utils import safe_parse_ip_address
ip, version = safe_parse_ip_address(address_string)

# DON'T: Trust external data without escaping
display_name = onionoo_data['nickname']  # UNSAFE
```

### Templates

```jinja2
{# DO: Let autoescape handle it #}
{{ relay.contact }}

{# DO: Use pre-escaped fields #}
{{ relay.nickname_escaped }}

{# DON'T: Disable escaping #}
{{ relay.nickname | safe }}  {# UNSAFE #}

{# DON'T: Disable autoescape #}
{% autoescape false %}  {# NEVER #}
```

## Reporting Vulnerabilities

1. Do NOT create public issues for security vulnerabilities
2. Contact repository maintainers privately
3. Include: description, reproduction steps, impact, suggested fix

## PR Security Checklist

- [ ] No XSS vulnerabilities introduced
- [ ] All user input validated
- [ ] All output properly escaped
- [ ] No sensitive data in commits
- [ ] Bandit scan passes

## AROI v3 Security Surfacing

When the upstream AROI validator
(`https://aroivalidator.1aeo.com/latest.json`) reports a
`secret_key_leaked` `error_category` for a relay, allium escalates that
relay to a **first-class security incident** category that surfaces:

- A `🚨 SECURITY` badge next to the operator's AROI status (renders
  alongside, NOT replacing, the cascade status).
- A dedicated `SECURITY INCIDENT — ROTATE FAMILY KEY` section above
  all other issue sections on the contact page, with an explicit
  `tor --keygen-family <newfile>` rotation hint sourced verbatim from
  the validator's `hint` field.
- A `🚨 SECURITY` per-relay flag on the affected relay-info page.
- A `🚨` marker on the misc-contacts listing for the operator.

This is allium's only "always above the fold" UI signal — a relay
publishing `.secret_family_key` content (instead of
`.public_family_id`) is a credential exposure that must be rotated
immediately. The validator detects this server-side; allium's job is to
make sure the affected operator sees it the next time they (or anyone)
loads their contact page.

See `allium/lib/aroi_validation.py::get_contact_validation_status` for
the bucketing logic and `allium/templates/macros.html::aroi_validation_badge`
+ `aroi_relay_detail_box` for the rendering.

## How to Verify

```bash
# Run CLI URL validation tests
pytest tests/unit/infrastructure/test_cli_url_validation.py

# Run template escaping tests
pytest tests/unit/templates/test_escaping.py

# Run full security scan
bandit -r allium/ -f json -o /tmp/security-report.json
cat /tmp/security-report.json | python3 -m json.tool | head -20
```
