"""Chart models built from a summary, and their static SVG rendering.

A model is plain data (series plus tagged marks). `render_svg` draws it for `charts/*.svg`; the
dashboard script draws the same model after filtering its marks by tag.
"""
from html import escape
import math
import statistics

from singlehost.stats import NOT_MEASURED, OFFERED_BOUND, is_number

MIB = 1024 ** 2
MAX_RAMP_STEPS = 5
NOT_CAPACITY = "Workloads that run at an offered rate are left out: their throughput is not capacity."
RAMPS = {1: (3,), 2: (1, 5), 3: (1, 3, 5), 4: (1, 2, 4, 5), 5: (1, 2, 3, 4, 5)}
PERCENTILES = ("p50_us", "p95_us", "p99_us")
WIDTH = 860
BAR, GAP, GROUP_PADDING = 12, 2, 12
TOP, AXIS_BAND = 64, 34
VALUE_GUTTER = 92
CHARACTER_WIDTH = 6.6
MAX_LABEL = 44
PANEL_COLUMNS, PANEL_WIDTH, PANEL_HEIGHT = 3, 270, 170

STYLE = """
.bg{fill:#fff}.ink{fill:#191919}.dim{fill:#666}.grid{stroke:#e7e7e7}.axis{stroke:#c2c2c2}.rule{stroke:#666}
.range{stroke:#666;stroke-width:1.5}.ring{stroke:#fff;stroke-width:2}
.o1{fill:#84b9f3}.o2{fill:#519ced}.o3{fill:#257de0}.o4{fill:#1b64be}.o5{fill:#0e3d7e}
.s1{fill:#257de0}.s2{fill:#f47230}.base{fill:#a3a3a3}
.line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.line.s1{stroke:#257de0;fill:none}.line.base{stroke:#a3a3a3;fill:none}
text{font:12px system-ui,-apple-system,"Segoe UI",sans-serif}.title{font-size:15px;font-weight:600}
@media (prefers-color-scheme:dark){
.bg{fill:#191919}.ink{fill:#efefef}.dim{fill:#9c9c9c}.grid{stroke:#303030}.axis{stroke:#474747}.rule,.range{stroke:#9c9c9c}
.ring{stroke:#191919}.o1{fill:#cce3fd}.o2{fill:#9dc8f7}.o3{fill:#6aabf1}.o4{fill:#338ced}.o5{fill:#1757ac}
.s1{fill:#338ced}.s2{fill:#e76624}.base{fill:#7d7d7d}
.line.s1{stroke:#338ced;fill:none}.line.base{stroke:#7d7d7d;fill:none}}
"""


# --- models --------------------------------------------------------------------------------------

def _tags(cell):
    return {name: cell.get(name) for name in ("scenario", "concurrency", "dataset", "arm")}


def _label(cell, with_arm=True):
    parts = [cell["scenario"], f"c{cell['concurrency']}"]
    return " · ".join(parts + ([cell["arm"]] if with_arm and cell.get("arm") else []))


def _mark(cell, metric, group, series, scale=1):
    summary = cell["metrics"][metric]
    if summary == NOT_MEASURED:
        return []
    return [{"group": group, "series": series, "value": summary["median"] / scale, "low": summary["min"] / scale,
             "high": summary["max"] / scale, "n": summary["n"], "tags": _tags(cell)}]


def _arm_series():
    return [{"key": "baseline", "label": "Baseline", "color": "base"},
            {"key": "candidate", "label": "Candidate", "color": "s1"}]


def _model(name, title, description, kind, unit, series, marks):
    return {"id": name, "title": title, "description": description, "kind": kind, "unit": unit,
            "series": series, "marks": marks}


def _closed_loop(cells):
    return [cell for cell in cells if cell["throughput_kind"] != OFFERED_BOUND]


def _throughput(cells):
    cells = _closed_loop(cells)
    description = f"Median valid operations per second. The thin line spans the repetitions. {NOT_CAPACITY}"
    levels = sorted({c["concurrency"] for c in cells})
    if any(c.get("arm") for c in cells):
        series = _arm_series()
        marks = [m for c in cells for m in _mark(c, "throughput", _label(c, False), c["arm"])]
    elif len(levels) <= MAX_RAMP_STEPS and levels:
        series = [{"key": f"c{level}", "label": f"{level} concurrent", "color": f"o{step}"}
                  for level, step in zip(levels, RAMPS[len(levels)])]
        marks = [m for c in cells for m in _mark(c, "throughput", c["scenario"], f"c{c['concurrency']}")]
    else:
        series = [{"key": "all", "label": "Throughput", "color": "s1"}]
        marks = [m for c in cells for m in _mark(c, "throughput", _label(c), "all")]
    return _model("throughput", "Throughput", description, "bars", "ops/s", series, marks)


def fewest_samples(cell):
    """The smallest latency sample count of any valid trial in the cell."""
    counts = cell["metrics"]["latency_count"]
    return NOT_MEASURED if counts == NOT_MEASURED else counts["min"]


def _p99_samples(cell, key):
    samples = fewest_samples(cell)
    if key != "p99_us" or samples == NOT_MEASURED:
        return {}
    return {"samples": samples, "note": f"p99 of at least {samples:,} samples per trial"}


def _latency(cells):
    series = [{"key": key, "label": key[:3], "color": f"o{step}"} for key, step in zip(PERCENTILES, RAMPS[3])]
    marks = [{**m, **_p99_samples(c, key)} for c in cells for key in PERCENTILES
             for m in _mark(c, key, _label(c), key, 1000)]
    marks = [m for m in marks if m["value"] > 0]
    return _model("latency", "Latency", "Median across repetitions of each trial's p50, p95 and p99, in "
                  "milliseconds on a logarithmic scale. Valid operations only. n is the smallest number of "
                  "samples behind any trial's p99.", "dots", "ms", series, marks)


def _by_service(cells, name, title, description, unit, suffix, scale=1):
    series = [{"key": "app", "label": "Ruxbase", "color": "s1"},
              {"key": "postgres", "label": "PostgreSQL", "color": "s2"}]
    marks = [m for c in cells for s in series for m in _mark(c, f"{s['key']}_{suffix}", _label(c), s["key"], scale)]
    return _model(name, title, description, "bars", unit, series, marks)


def _scalability(cells):
    cells = _closed_loop(cells)
    levels = {}
    for cell in cells:
        if cell["metrics"]["throughput"] != NOT_MEASURED:
            levels.setdefault(cell["scenario"], set()).add(cell["concurrency"])
    has_arms = any(c.get("arm") for c in cells)
    series = _arm_series() if has_arms else [{"key": "all", "label": "Throughput", "color": "s1"}]
    marks = [{**m, "x": c["concurrency"]} for c in cells if len(levels.get(c["scenario"], ())) > 1
             for m in _mark(c, "throughput", c["scenario"], c.get("arm") or "all")]
    return _model("scalability", "Scalability", "Median throughput as concurrency grows. Each panel has its own "
                  f"vertical scale. {NOT_CAPACITY}", "lines", "ops/s", series, marks)


def _realtime(cells):
    marks = [{"group": _label(c), "series": "all", "value": c["realtime"]["delivery_pct"],
              "low": c["realtime"]["delivery_pct"], "high": c["realtime"]["delivery_pct"], "n": c["valid_trials"],
              "note": "{delivered} of {expected} delivered, {missing} missing, {duplicates} duplicated".format(
                  **c["realtime"]), "tags": _tags(c)}
             for c in cells if c.get("realtime") and is_number(c["realtime"]["delivery_pct"])]
    return _model("realtime", "Realtime delivery", "Share of expected events that subscribers received, over all "
                  "valid repetitions.", "bars", "%", [{"key": "all", "label": "Delivered", "color": "s1"}], marks)


def _comparison(comparison, dataset):
    marks = []
    for cell in (comparison or {"cells": []})["cells"]:
        for key, label in (("throughput", "throughput"), ("p95_us", "p95 latency")):
            if key == "throughput" and cell["throughput_kind"] == OFFERED_BOUND:
                continue
            points = [p for p in cell["metrics"][key]["paired_differences_pct"] if is_number(p)]
            if points:
                marks.append({"group": f"{_label(cell)} · {label}", "series": "all", "points": points,
                              "value": statistics.median(points), "low": min(points), "high": max(points),
                              "n": len(points), "note": cell["metrics"][key]["verdict"],
                              "tags": {**_tags(cell), "dataset": dataset}})
    return _model("comparison", "Candidate against baseline", "Percent difference of each paired repetition. Higher "
                  "throughput and lower latency are better. Threshold rules, not statistical proof. "
                  "Throughput at an offered rate is left out: it is not capacity.", "diff", "%",
                  [{"key": "all", "label": "Paired repetition", "color": "s1"}], marks)


def build_models(summary):
    cells = summary["cells"]
    return [
        _throughput(cells), _latency(cells),
        _by_service(cells, "cpu", "CPU per valid operation", "Median container CPU time between "
                    "the samples taken before and after the trial, divided by valid operations.",
                    "µs/op", "cpu_us_per_valid_op"),
        _by_service(cells, "memory", "Memory", "Highest container memory in any sample from just before to just "
                    "after the trial, including page cache.", "MiB", "memory_bytes", MIB),
        _scalability(cells), _realtime(cells),
        _comparison(summary.get("comparison"), summary["dataset"].get("posts")),
    ]


# --- SVG -----------------------------------------------------------------------------------------

def number(value):
    """Compact figure: 1,284 / 12.9K / 3.4M."""
    for limit, unit, suffix in ((1e6, 1e6, "M"), (1e4, 1e3, "K")):
        if abs(value) >= limit:
            return f"{value / unit:,.1f}".removesuffix(".0") + suffix
    if abs(value) >= 100 or value == int(value):
        return f"{value:,.0f}"
    return f"{value:.3g}"


def nice_ticks(high, count=4):
    """Round tick values from zero to at least `high`."""
    raw = (high or 1) / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw * 0.999)
    return [step * i for i in range(math.ceil(high / step - 1e-9) + 1)] if high else [0, step]


def _text(x, y, text, css="dim", anchor="start"):
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{css}" text-anchor="{anchor}">{escape(str(text))}</text>'


def _line(x1, y1, x2, y2, css):
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" class="{css}"/>'


def _groups(marks):
    groups = {}
    for mark in marks:
        groups.setdefault(mark["group"], []).append(mark)
    return groups


def _gutter(groups):
    return min(max(len(g) for g in groups), MAX_LABEL) * CHARACTER_WIDTH + 24


def _short(label):
    return label if len(label) <= MAX_LABEL else label[:MAX_LABEL - 1] + "…"


def _bar(x, y, width, css):
    radius = min(4, width)
    return (f'<path class="{css}" d="M{x:.1f} {y:.1f}h{width - radius:.1f}a{radius:.1f} {radius:.1f} 0 0 1 '
            f'{radius:.1f} {radius:.1f}v{BAR - 2 * radius:.1f}a{radius:.1f} {radius:.1f} 0 0 1 -{radius:.1f} '
            f'{radius:.1f}h-{width - radius:.1f}z"/>')


def _axis(ticks, position, bottom, unit):
    out = [_line(position(t), TOP, position(t), bottom, "grid") for t in ticks]
    return out + [_text(position(t), bottom + 16, number(t) + ("%" if unit == "%" else ""), anchor="middle")
                  for t in ticks]


def _draw_bars(model):
    groups, colors = _groups(model["marks"]), {s["key"]: s["color"] for s in model["series"]}
    left = _gutter(groups)
    ticks = [0, 25, 50, 75, 100] if model["unit"] == "%" else nice_ticks(max(m["high"] for m in model["marks"]))
    top_value = max(ticks[-1], max(m["high"] for m in model["marks"]))

    def position(value):
        return left + value / top_value * (WIDTH - left - VALUE_GUTTER)
    body, y = [], TOP + GROUP_PADDING / 2
    for group, marks in groups.items():
        height = len(marks) * (BAR + GAP) - GAP
        body.append(_text(left - 10, y + height / 2 + 4, _short(group), "ink", "end"))
        for mark in marks:
            body.append(_bar(left, y, position(mark["value"]) - left, colors[mark["series"]]))
            if mark["high"] > mark["low"]:
                body.append(_line(position(mark["low"]), y + BAR / 2, position(mark["high"]), y + BAR / 2, "range"))
            body.append(_text(position(mark["high"]) + 6, y + BAR - 2, number(mark["value"]), "ink"))
            y += BAR + GAP
        y += GROUP_PADDING - GAP
    return _axis(ticks, position, y, model["unit"]) + body + [_line(left, TOP, left, y, "axis")], y + AXIS_BAND


def _draw_dots(model):
    groups, colors = _groups(model["marks"]), {s["key"]: s["color"] for s in model["series"]}
    left = _gutter(groups)
    values = [m["value"] for m in model["marks"]]
    low, high = math.floor(math.log10(min(values))), math.ceil(math.log10(max(values)))
    high = max(high, low + 1)

    def position(value):
        return left + 8 + (math.log10(value) - low) / (high - low) * (WIDTH - left - 8 - VALUE_GUTTER)
    body, y = [], TOP + 12
    for group, marks in groups.items():
        ends = [position(m["value"]) for m in marks]
        body += [_text(left - 10, y + 4, _short(group), "ink", "end"), _line(min(ends), y, max(ends), y, "axis")]
        body += [f'<circle cx="{position(m["value"]):.1f}" cy="{y}" r="5" class="ring {colors[m["series"]]}"/>'
                 for m in reversed(marks)]
        body += [_text(WIDTH - VALUE_GUTTER + 12, y + 4, f"n ≥ {m['samples']:,}") for m in marks if "samples" in m]
        y += 24
    bottom = y - 6
    return _axis([10.0 ** e for e in range(low, high + 1)], position, bottom, "ms") + body, bottom + AXIS_BAND


def _draw_diff(model):
    groups = _groups(model["marks"])
    left, right = _gutter(groups), WIDTH - 150
    ticks = nice_ticks(max(max(abs(m["low"]), abs(m["high"])) for m in model["marks"]) or 1, 2)
    extent = ticks[-1]

    def position(value):
        return (left + right) / 2 + value / extent * (right - left) / 2
    body, y = [], TOP + 12
    for group, (mark, *_) in groups.items():
        body.append(_text(left - 10, y + 4, _short(group), "ink", "end"))
        body.append(_line(position(mark["low"]), y, position(mark["high"]), y, "range"))
        body += [f'<circle cx="{position(p):.1f}" cy="{y}" r="4.5" class="ring s1"/>' for p in mark["points"]]
        body.append(_text(right + 12, y + 4, mark["note"].replace("_", " ").lower(), "ink"))
        y += 24
    bottom = y - 6
    marks = sorted({-t for t in ticks} | set(ticks))
    return (_axis(marks, position, bottom, "%") + [_line(position(0), TOP, position(0), bottom, "rule")] + body,
            bottom + AXIS_BAND)


def _draw_lines(model):
    colors, body, bottom = {s["key"]: s["color"] for s in model["series"]}, [], TOP
    for index, (group, marks) in enumerate(_groups(model["marks"]).items()):
        x0 = 56 + (index % PANEL_COLUMNS) * (PANEL_WIDTH + 14)
        y0 = TOP + 24 + (index // PANEL_COLUMNS) * (PANEL_HEIGHT + 40)
        width, height = PANEL_WIDTH - 60, PANEL_HEIGHT - 44
        levels = sorted({m["x"] for m in marks})
        ticks = nice_ticks(max(m["high"] for m in marks), 2)

        def point(mark, value):
            return (x0 + levels.index(mark["x"]) / max(len(levels) - 1, 1) * width,
                    y0 + height - value / ticks[-1] * height)
        body.append(_text(x0, y0 - 12, _short(group), "ink"))
        for tick in ticks:
            y = y0 + height - tick / ticks[-1] * height
            body += [_line(x0, y, x0 + width, y, "axis" if tick == 0 else "grid"),
                     _text(x0 - 8, y + 4, number(tick), anchor="end")]
        body += [_text(x0 + i / max(len(levels) - 1, 1) * width, y0 + height + 18, f"c{level}", anchor="middle")
                 for i, level in enumerate(levels)]
        for key, color in colors.items():
            own = sorted((m for m in marks if m["series"] == key), key=lambda m: m["x"])
            path = " ".join("{:.1f},{:.1f}".format(*point(m, m["value"])) for m in own)
            body.append(f'<polyline points="{path}" class="line {color}"/>')
            for m in own:
                (x, y), (_, high), (_, low) = point(m, m["value"]), point(m, m["high"]), point(m, m["low"])
                body += [_line(x, high, x, low, "range"), f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" class="ring {color}"/>']
        bottom = y0 + PANEL_HEIGHT
    return body, bottom


def _legend(series):
    if len(series) < 2:
        return []
    out, x = [], 16.0
    for item in series:
        out += [f'<rect x="{x:.1f}" y="40" width="12" height="12" rx="2" class="{item["color"]}"/>',
                _text(x + 18, 50, item["label"])]
        x += 18 + len(item["label"]) * CHARACTER_WIDTH + 22
    return out


DRAW = {"bars": _draw_bars, "dots": _draw_dots, "diff": _draw_diff, "lines": _draw_lines}


def render_svg(model):
    """One standalone SVG file. A model without marks says that nothing was measured."""
    title, description = f"{model['title']} ({model['unit']})", model["description"]
    if model["marks"]:
        body, height = DRAW[model["kind"]](model)
        body = _legend(model["series"]) + body
    else:
        body, height = [_text(16, 60, "Not measured in this run.")], 84
        description = "Not measured in this run. " + description
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height:.0f}" width="{WIDTH}" '
            f'height="{height:.0f}" role="img" aria-labelledby="title desc">'
            f'<title id="title">{escape(title)}</title><desc id="desc">{escape(description)}</desc>'
            f'<style>{STYLE}</style><rect width="100%" height="100%" class="bg"/>'
            f'{_text(16, 26, title, "ink title")}{"".join(body)}</svg>\n')
