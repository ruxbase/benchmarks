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
    "The server is warmed up before resource sampling starts. One sample is taken right before and one right after "
    "each trial. CPU, throttling, IO, WAL, checkpoint and steal figures are the difference between these two samples "
    "and are never interpolated. Memory and connection figures are the highest of all samples from the first to the "
    "last. CPU per operation covers the Ruxbase and PostgreSQL containers, not the load generator.",
    "A p99 is shown with n, the number of latency samples behind it. For repeated trials n is the smallest count.",
    "In a comparison, baseline and candidate trials alternate in a predeclared order and are compared pair by pair.",
)
LIMITATIONS = (
    "Engine behaviour, not tuned away: a create, update or delete response can be held for up to 2 s when no "
    "realtime client is connected. It mostly affects write throughput and mean latency at concurrency 1; "
    "slow_ops_1500ms counts such operations per trial.",
    "Diagnostic only: not ranked, not production certified, and not comparable with other products or hosts.",
    "The load generator shares the host with the system it measures, so it can compete for CPU caches, memory "
    "bandwidth and disk.",
    "Loopback container networking hides the latency and limits of a real network.",
    "Fixed concurrency and fixed request count are closed loops: a client sends its next request only after the "
    "previous answer. While the server stalls, requests that would have arrived are never sent, so high percentiles "
    "look better than independent users would see (coordinated omission). Only the fixed arrival rate model keeps "
    "offering requests during a stall.",
    "Realtime and fixed arrival rate workloads are bounded by their offered rate. Their throughput says nothing about "
    "capacity, so it is left out of the throughput and scalability charts.",
    "Resource figures cover slightly more than the generator's timed window. They include idle time on both sides, the "
    "generator's start-up requests and realtime subscriptions, and after the window its read-back of a sample of its writes "
    "or its one second wait for duplicate realtime events. With a fixed arrival rate they also include starting k6 and its checks before and after the load. The trial table and "
    "results.csv show this extra time as sampling padding.",
    "Sampling overhead is part of the result. About once per second a psql process queries the measured database from "
    "inside the PostgreSQL container, and its CPU and memory are charged to PostgreSQL. Reading the cgroup files "
    "costs host CPU.",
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
