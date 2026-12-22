"""Render the self-contained offline dashboard (`report.html`).

Everything is inlined: no external request is possible under the page's content security policy.
Measured data travels only as escaped JSON and is drawn with `textContent` by the page script.
"""
import base64
import hashlib
from html import escape
import json
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"

METHODOLOGY = (
    "One host runs Ruxbase, PostgreSQL and the load generator in separate containers with fixed CPU and memory limits.",
    "Every operation's response body is checked. Only operations with the expected status and a correct body are "
    "valid; throughput counts valid operations and latency covers valid operations only.",
    "Repeated trials are summarised by their median and range. Percentiles of separate trials are never averaged; "
    "pooled percentiles come from merged histograms whose buckets are at most 1.6% wide.",
    "CPU, IO and WAL counters are interpolated to the exact measured window. Memory is the highest sample inside "
    "the window. CPU per operation covers the Ruxbase and PostgreSQL containers, not the load generator.",
    "In a comparison, baseline and candidate trials alternate in a predeclared order and are compared pair by pair.",
)
LIMITATIONS = (
    "Diagnostic only: not ranked, not production certified, and not comparable with other products or hosts.",
    "The load generator shares the host with the system it measures, so it can compete for CPU caches, memory "
    "bandwidth and disk.",
    "Loopback container networking hides the latency and limits of a real network.",
    "Short trials and few repetitions cannot establish statistical significance.",
    "Values shown as not measured were unavailable. They are never replaced by zero.",
)


def embed_json(value):
    """JSON that is safe inside a <script> element."""
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for character in "<>&\u2028\u2029":
        text = text.replace(character, f"\\u{ord(character):04x}")
    return text


def _hash(text):
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def _policy(style, script):
    return (f"default-src 'none'; style-src {_hash(style)}; script-src {_hash(script)}; "
            "img-src data:; base-uri 'none'; form-action 'none'")


def _items(texts):
    return "".join(f"<li>{escape(text)}</li>" for text in texts)


def render(summary, models):
    """Return the complete HTML document for one summary and its chart models."""
    style = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
    script = "".join((ASSETS / name).read_text(encoding="utf-8") for name in ("charts.js", "dashboard.js"))
    values = {
        "POLICY": escape(_policy(style, script), quote=True),
        "TITLE": escape(f"Ruxbase single-host benchmark: {summary['profile']}"),
        "STYLE": style,
        "LOGO": (ASSETS / "logo.svg").read_text(encoding="utf-8").strip(),
        "METHODOLOGY": _items(METHODOLOGY),
        "LIMITATIONS": _items(LIMITATIONS),
        "DATA": embed_json({"summary": summary, "models": models}),
        "SCRIPT": script,
    }
    parts = (ASSETS / "dashboard.html").read_text(encoding="utf-8").split("%%")
    # Odd parts are placeholder names; joining once means inserted values are never re-expanded.
    return "".join(values[part] if index % 2 else part for index, part in enumerate(parts))
