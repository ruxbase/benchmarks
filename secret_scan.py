"""Find credential-looking values in logs, receipts and diagnostic output.

Reports file names and match counts only; never the matched text. Placeholders such as
${VAR:?required} and the literal <redacted> are not findings. Credential stores that are
deliberately written with credentials (synthetic users, secrets/ directories) are excluded
by name, so the scan targets output that must never carry them.
"""
import re
from pathlib import Path

EXCLUDED_NAMES = frozenset({"users.local.json", "auth.json", "superuser.env", ".env"})
URL_CREDENTIAL = re.compile(r"[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@]+)@")
KEYED_SECRET = re.compile(
    r"""(?ix)["']?(\w*(?:password|passwd|secret|token|api[_-]?key)\w*)["']?\s*[:=]\s*["']?([^"'\s,}]+)""")
PLACEHOLDER = re.compile(r"^(\$\{[^}]*\}|<redacted>|\*+|)$")
NON_SECRET_VALUE = re.compile(r"^(true|false|null|-?\d+(\.\d+)?)$", re.IGNORECASE)


def is_placeholder(value):
    return PLACEHOLDER.fullmatch(value) is not None or NON_SECRET_VALUE.fullmatch(value) is not None


PLACEHOLDER_TOKEN = re.compile(r"\$\{[^}]*\}|<redacted>")


def findings(text):
    """Return a list of kinds ('url-credential' or 'keyed:<name>') for every credential-looking value."""
    text = PLACEHOLDER_TOKEN.sub("", text)
    kinds = []
    for match in URL_CREDENTIAL.finditer(text):
        if not is_placeholder(match.group(1)):
            kinds.append("url-credential")
    for match in KEYED_SECRET.finditer(text):
        if not is_placeholder(match.group(2)):
            kinds.append("keyed:" + match.group(1).lower())
    return kinds


def scan_tree(root, suffixes=(".json", ".log", ".stdout", ".stderr", ".txt", ".yml", ".yaml")):
    """Return {relative path: sorted kinds} for every flagged file under root. Values never returned."""
    root = Path(root)
    report = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in EXCLUDED_NAMES or path.suffix not in suffixes:
            continue
        kinds = findings(path.read_text(errors="replace"))
        if kinds:
            report[str(path.relative_to(root))] = sorted(set(kinds))
    return report
