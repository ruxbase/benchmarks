"""Keep credentials and private identifiers out of every run directory.

`scrub*` replaces sensitive text with a placeholder; `find` reports only the kinds of matches so
a refusal never repeats the secret. Extends the keyed-secret scan in `secret_scan.py` with tokens,
addresses, host names and home paths.
"""
import ipaddress
import re

import secret_scan

PLACEHOLDER = "<redacted>"
MINIMUM_HOSTNAME_LENGTH = 4
# Scenario names such as auth_password are keys of check results.
STATUS_WORDS = frozenset({"PASS", "FAIL", "UNSUPPORTED", "NOT_MEASURED", "NOT_RUN", "VALID", "INVALID", "FAILED", "TIMEOUT"})
SECRET_WORD = r"(?:password|passwd|passphrase|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)"
IDENTITY_WORD = r"(?:hostname|host_name|nodename|machine_id|boot_id|serial_number)"
SECRET_KEY = re.compile(rf"(?i)^(?:.*[_-])?(?:{SECRET_WORD}|{IDENTITY_WORD})$")
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.]*\d)")
IPV6 = re.compile(r"(?<![\w:])\[?([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})\]?(?![\w:])")

PATTERNS = (
    ("jwt", re.compile(r"\beyJ[\w-]{5,}\.[\w-]+(?:\.[\w-]*)?"), PLACEHOLDER),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
     PLACEHOLDER),
    ("authorization", re.compile(r"(?i)\b(bearer|basic)\s+(?!<redacted>)[\w+/.~-]{8,}=*"), rf"\1 {PLACEHOLDER}"),
    ("url-credential", re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)(?!<redacted>)[^\s/@\"'<>]+@"), rf"\1{PLACEHOLDER}@"),
    ("keyed-secret", re.compile(
        rf"(?i)\b([\w-]*{SECRET_WORD}[\"']?\s*(?:=|:\s*)\s*[\"']?)(?!bearer\b|basic\b)"
        r"([A-Za-z0-9$!%*+/._~-][^\s\"',}&<]*)"), None),
    ("account", re.compile(r"(?<![\w.+/-])[\w.+-]+@(?!sha256:)(?!\d+\.\d+\.\d+(?![.\d]))[A-Za-z0-9][\w.-]*"), PLACEHOLDER),
    ("home-path", re.compile(r"(?i)(?:/(?:home|Users)/|/root(?=/)|/private/|/var/folders/|\b[A-Z]:\\Users\\)[^\s\"'<>:,;)]*"),
     PLACEHOLDER),
    ("private-host", re.compile(r"(?i)\b(?:[a-z0-9-]+\.)+(?:local|lan|internal|home|localdomain|corp)\b(?!\.?[\w(])"),
     PLACEHOLDER),
)


class RedactionError(ValueError):
    """Sensitive text would have been written. The message names kinds, never values."""


def _is_harmless(value):
    return secret_scan.is_placeholder(value) or value in STATUS_WORDS


def _keyed(match):
    if _is_harmless(match[2]):
        return match[0]
    return match[1] + PLACEHOLDER


def _is_private_address(text):
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return not (address.is_loopback or address.is_unspecified)


def _address(match):
    text = match[1] if match.lastindex else match[0]
    return PLACEHOLDER if _is_private_address(text) else match[0]


def scrub(text, hostnames=()):
    """Return text with every sensitive value replaced. Applying it twice changes nothing more."""
    for _, pattern, replacement in PATTERNS:
        text = pattern.sub(replacement or _keyed, text)
    text = IPV6.sub(_address, IPV4.sub(_address, text))
    for name in hostnames:
        if len(name) >= MINIMUM_HOSTNAME_LENGTH and name.lower() != "localhost":
            text = re.sub(rf"(?i)(?<![\w-]){re.escape(name)}(?![\w-])", PLACEHOLDER, text)
    return text


def scrub_value(value, hostnames=()):
    """Return a scrubbed copy of a JSON value; string values under secret-like keys are replaced."""
    if isinstance(value, str):
        return scrub(value, hostnames)
    if isinstance(value, (list, tuple)):
        return [scrub_value(item, hostnames) for item in value]
    if isinstance(value, dict):
        return {scrub(str(key), hostnames): PLACEHOLDER if _is_secret_item(key, item)
                else scrub_value(item, hostnames) for key, item in value.items()}
    return value


def _is_secret_item(key, value):
    return isinstance(value, str) and not _is_harmless(value) and SECRET_KEY.match(str(key)) is not None


def find(text):
    """Return the sorted kinds of sensitive text present. Values are never returned."""
    kinds = {name for name, pattern, replacement in PATTERNS
             if pattern.sub(replacement or _keyed, text) != text}
    if any(_is_private_address(match[0]) for match in IPV4.finditer(text)):
        kinds.add("ip-address")
    return sorted(kinds)


def assert_clean(name, text):
    kinds = find(text)
    if kinds:
        raise RedactionError(f"{name}: refusing to keep sensitive text ({', '.join(kinds)})")
