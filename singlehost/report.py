"""Turn a run directory's raw evidence into its reports, and verify a finished directory.

`summary.json` is a pure function of the raw files, so `verify_run` can rebuild and compare it.
Nothing derived contains a generation time or anything else that would break that.
"""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import socket

from singlehost import charts, dashboard, redact
from singlehost.compare import compare
from singlehost.trials import limiting_reasons
from singlehost.stats import (NOT_MEASURED, OFFERED_BOUND, histogram_count, histogram_percentile, is_number,
                              summarize_cells, throughput_kind, trial_metrics)

JSON_INPUTS = ("manifest.json", "environment.json", "validation.json")
LINE_INPUTS = ("measurements.jsonl", "resources.jsonl")
CHARTS = ("throughput", "latency", "cpu", "memory", "scalability", "realtime", "comparison")
OUTPUTS = ("summary.json", "results.csv", "report.md", "report.html", *(f"charts/{name}.svg" for name in CHARTS))
SUMS = "SHA256SUMS"
STATUSES = ("VALID", "INVALID", "FAILED", "UNSUPPORTED", "TIMEOUT")
COUNTS = ("attempted", "completed", "successful", "valid_ops", "http_errors", "timeouts", "transport_errors",
          "semantic_failures", "incorrect_bodies", "unexpected_authz", "dropped")
FAILURES = ("http_errors", "timeouts", "transport_errors", "semantic_failures", "incorrect_bodies", "unexpected_authz")
TRIAL_FIELDS = ("trial_id", "scenario", "model", "concurrency", "dataset", "arm", "revision", "repetition", "order",
                "status", "reasons", "restored", "warmup", *COUNTS, "failed_ops", *trial_metrics({}, {}), "throughput_kind",
                "generator_saturated", "sampling_padding_ms")
PERCENTILES = {"p50_us": 0.5, "p90_us": 0.9, "p95_us": 0.95, "p99_us": 0.99}


class EvidenceError(RuntimeError):
    """Sealed raw evidence no longer matches its checksums."""


# --- input ---------------------------------------------------------------------------------------

def _reject_constant(name):
    raise ValueError(f"non-finite number {name}")


def _parse(text):
    return json.loads(text, parse_constant=_reject_constant)


def load_run(run_dir):
    """Read the raw files. Raises ValueError or OSError when one is missing or malformed."""
    run_dir, run = Path(run_dir), {}
    for name in JSON_INPUTS + LINE_INPUTS:
        text = (run_dir / name).read_text(encoding="utf-8")
        try:
            value = _parse(text) if name in JSON_INPUTS else [_parse(x) for x in text.splitlines() if x.strip()]
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from None
        rows = [value] if name in JSON_INPUTS else value
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"{name}: JSON object expected")
        run[name.partition(".")[0]] = value
    for row in run["measurements"]:
        if not isinstance(row.get("trial_id"), str) or "scenario" not in row or row.get("status") not in STATUSES:
            raise ValueError("measurements.jsonl: every row needs trial_id, scenario and a known status")
    if not all(isinstance(row.get("trial_id"), str) for row in run["resources"]):
        raise ValueError("resources.jsonl: every row needs a trial_id")
    return run


# --- summary -------------------------------------------------------------------------------------

def _sampling_padding_ms(resource):
    """How much longer the sampled interval was than the generator's timed window."""
    spans = [resource.get(name) or {} for name in ("interval", "window")]
    edges = [span.get(edge) for span in spans for edge in ("end_unix_ms", "start_unix_ms")]
    if not all(is_number(edge) for edge in edges):
        return NOT_MEASURED
    return (edges[0] - edges[1]) - (edges[2] - edges[3])


def _trial(row, resource, dataset):
    counts = {name: row[name] if is_number(row.get(name)) else NOT_MEASURED for name in COUNTS}
    failures = [counts[name] for name in FAILURES]
    values = {
        "dataset": dataset, **{k: row.get(k) for k in TRIAL_FIELDS if k in row}, **counts,
        "reasons": "; ".join(str(reason) for reason in row.get("reasons") or []),
        "failed_ops": sum(failures) if all(is_number(f) for f in failures) else NOT_MEASURED,
        **trial_metrics(row, resource),
        "throughput_kind": throughput_kind(row),
        "generator_saturated": resource.get("generator_saturated", NOT_MEASURED),
        "sampling_padding_ms": _sampling_padding_ms(resource),
    }
    return {name: values.get(name) for name in TRIAL_FIELDS}


def _warnings(run, trials):
    manifest, environment = run["manifest"], run["environment"]
    bad = sum(trial["status"] != "VALID" for trial in trials)
    repetitions = {}
    for trial in trials:
        key = tuple(trial[name] for name in ("scenario", "concurrency", "dataset", "arm"))
        repetitions[key] = repetitions.get(key, 0) + (trial["status"] == "VALID")
    checks = (
        (manifest.get("status") != "COMPLETE", "The run is incomplete."),
        (run["validation"].get("status") != "PASS", "Correctness validation did not pass."),
        (not trials, "No trial was recorded."),
        (bad, f"{bad} of {len(trials)} trials are not valid and are left out of the medians."),
        (any(count < 3 for count in repetitions.values()), "Some workloads have fewer than three valid repetitions."),
        (any(t["generator_saturated"] is True for t in trials),
         "The load generator was saturated in some trials: their throughput reflects the generator, not Ruxbase."),
        (any(t["generator_saturated"] == NOT_MEASURED for t in trials),
         "Load generator saturation was not measured in some trials."),
        (any(t["cpu_us_per_valid_op"] == NOT_MEASURED for t in trials), "CPU cost was not measured in some trials."),
        (any(t["throughput_kind"] == OFFERED_BOUND for t in trials),
         "Some workloads ran at an offered rate: their throughput is not capacity."),
        (environment.get("emulated") is True, "Containers ran under CPU emulation; timings are not meaningful."),
        (any(not (limit or {}).get("verified") for limit in (environment.get("limits") or {}).values()),
         "Some container limits were not verified."),
    )
    return [text for failed, text in checks if failed]


def revisions_of(summary, armed):
    """Tested revision per arm; a comparison records its source per arm, even with no rows."""
    if armed:
        return {row["arm"]: row.get("revision") for row in armed}
    source = summary["source"]
    if "revision" in source:
        return {"tested": source["revision"]}
    return {arm: entry.get("revision") for arm, entry in source.items()}


def build_summary(run):
    """Derive the summary from raw evidence only."""
    manifest, resources = run["manifest"], {row["trial_id"]: row for row in run["resources"]}
    dataset = manifest.get("dataset") or {}
    trials = [_trial(row, resources.get(row["trial_id"], {}), dataset.get("posts")) for row in run["measurements"]]
    armed = [row for row in run["measurements"] if row.get("arm")]
    if armed and len(armed) != len(run["measurements"]):
        raise ValueError("measurements.jsonl: some trials have no arm")
    summary = {
        "schema": 1, "run_id": manifest.get("run_id"), "profile": str(manifest.get("profile")),
        "status": manifest.get("status"), "label": "DIAGNOSTIC / NOT RANKED",
        "ranked_ready": False, "production_certified": False, "production_status": "PRODUCTION_NO_GO",
        "workload_contract": manifest.get("workload_contract"), "source": manifest.get("source") or {},
        "dataset": dataset, "resource_profile": manifest.get("resource_profile"),
        "timings": manifest.get("timings") or {}, "environment": run["environment"], "validation": run["validation"],
        "warnings": _warnings(run, trials), "limitations": list(dashboard.LIMITATIONS),
        "cells": summarize_cells(run["measurements"], run["resources"], dataset.get("posts")),
        "trial_fields": list(TRIAL_FIELDS), "trials": trials,
    }
    if not armed:
        return {**summary, "revisions": revisions_of(summary, armed)}
    return {**summary, "revisions": revisions_of(summary, armed),
            "comparison": compare(run["measurements"], run["resources"], (manifest.get("plan") or {}).get("thresholds"))}


# --- rendering -----------------------------------------------------------------------------------

def csv_field(value):
    """Prefix text that a spreadsheet would run as a formula."""
    if value is None:
        return ""
    if isinstance(value, str) and value.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def render_csv(summary):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(TRIAL_FIELDS)
    writer.writerows([csv_field(trial[name]) for name in TRIAL_FIELDS] for trial in summary["trials"])
    return out.getvalue()


def _md(value):
    text = " ".join(str(value).split())
    for character in "\\`*_[]<>|":
        text = text.replace(character, f"&#{ord(character)};")
    return text


def _table(header, rows):
    lines = [header, ["---"] * len(header), *([_md(value) for value in row] for row in rows)]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _median(summary, scale=1, suffix=""):
    return "not measured" if summary == NOT_MEASURED else charts.number(summary["median"] / scale) + suffix


def _throughput(cell):
    offered = cell["throughput_kind"] == OFFERED_BOUND and cell["metrics"]["throughput"] != NOT_MEASURED
    return _median(cell["metrics"]["throughput"], suffix=" (offered)" if offered else "")


def _p99(cell):
    samples = charts.fewest_samples(cell)
    counted = f" (n ≥ {samples:,})" if is_number(samples) else ""
    return _median(cell["metrics"]["p99_us"], 1000) + counted


def _change(metric):
    return f"{metric['change_pct']:+.1f}%" if is_number(metric["change_pct"]) else "not measured"


def _cell_rows(summary):
    for cell in summary["cells"]:
        m = cell["metrics"]
        yield (cell["scenario"], cell["concurrency"], cell["arm"] or "–", f"{cell['valid_trials']} of {cell['trials']}",
               cell["restored_trials"], _throughput(cell), _median(m["p50_us"], 1000), _median(m["p95_us"], 1000),
               _p99(cell), _median(m["cpu_us_per_valid_op"]),
               _median(m["app_memory_bytes"], charts.MIB), _median(m["postgres_memory_bytes"], charts.MIB))


def _comparison_section(comparison):
    rows = [(c["scenario"], c["concurrency"], c["verdict"], c["valid_pairs"], _change(c["metrics"]["throughput"]),
             _change(c["metrics"]["p95_us"]), _change(c["resources"]["cpu_us_per_valid_op"]),
             "; ".join(c["confounders"]) or "none") for c in comparison["cells"]]
    header = ("Workload", "Concurrency", "Verdict", "Valid pairs", "Throughput", "p95", "CPU per op", "Confounders")
    return ["## Baseline against candidate", comparison["statement"], _table(header, rows)]


# Phases that follow one another, each with the parts measured inside it.
WALL_PHASES = (("build", ()), ("service_start", ()),
               ("provision", ("provision_seed", "prepare_scenarios", "snapshot_create",
                              "snapshot_restore", "template_save")),
               ("check", ()), ("reset", ("database_reset", "app_restart")), ("warmup", ()),
               ("measured", ()), ("unusable", ()))


def _wall_time_section(timings):
    def seconds(name):
        value = timings.get(f"{name}_seconds")
        return value if is_number(value) else None

    rows, accounted = [], 0.0
    for phase, parts in WALL_PHASES:
        if seconds(phase) is None:
            continue
        accounted += seconds(phase)
        rows.append((phase.replace("_", " "), f"{seconds(phase):.1f}"))
        rows += [(f"of which {part.replace('_', ' ')}", f"{seconds(part):.1f}")
                 for part in parts if seconds(part) is not None]
    if not rows:
        return []
    total = seconds("total")
    if total is not None:
        rows += [("other", f"{total - accounted:.1f}"), ("total", f"{total:.1f}")]
    return ["## Wall time", "Rows that are not \"of which\" do not overlap; other is time outside any "
            "named phase. A missing phase was not reached. Report and cleanup happen after the evidence "
            "is written; their times are in the timing file beside the run directory.",
            _table(("Phase", "Seconds"), rows)]


def render_markdown(summary):
    environment = summary["environment"]
    revisions = ", ".join(f"{name} {revision}" for name, revision in summary["revisions"].items())
    facts = (("Run", summary["run_id"]), ("Profile", summary["profile"]), ("Status", summary["status"]),
             ("Validation", summary["validation"].get("status")), ("Ruxbase revision", revisions),
             ("Dataset", f"{summary['dataset'].get('posts')} posts, seed {summary['dataset'].get('seed')}"),
             *((name, environment.get(key, "not recorded")) for name, key in (
                 ("Architecture", "arch"), ("CPUs", "cpus"), ("Memory (bytes)", "memory_bytes"), ("Disk", "disk_type"),
                 ("Kernel", "kernel_release"), ("Docker", "docker_version"), ("PostgreSQL", "postgres_version"))))
    header = ("Workload", "Concurrency", "Revision", "Valid trials", "Of these restored", "Throughput (ops/s)", "p50 (ms)", "p95 (ms)",
              "p99 (ms)", "CPU per op (µs)", "Ruxbase memory (MiB)", "PostgreSQL memory (MiB)")
    parts = ["# Ruxbase single-host benchmark", "**DIAGNOSTIC / NOT RANKED.** Not production certified.",
             "\n".join(f"- {_md(warning)}" for warning in summary["warnings"]),
             _table(("Property", "Value"), facts), "## Results", "Medians of valid repetitions. Restored counts the valid trials that started from a freshly restored "
             "database; results.csv shows this and the warm-up for every trial.",
             _table(header, _cell_rows(summary))]
    if summary.get("comparison"):
        parts += _comparison_section(summary["comparison"])
    parts += _wall_time_section(summary["timings"])
    parts += ["## Charts", *(f"![{name}](charts/{name}.svg)" for name in CHARTS)]
    for title, texts in (("Methodology", dashboard.METHODOLOGY), ("Limitations", summary["limitations"])):
        parts += [f"## {title}", "\n".join(f"- {text}" for text in texts)]
    return "\n\n".join(part for part in parts if part) + "\n"


# --- writing -------------------------------------------------------------------------------------

def _dump(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _write(path, text):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="")
    os.replace(temporary, path)


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(run_dir):
    """Every regular file except the checksum list, as sorted relative names. Links are refused."""
    found = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symbolic link in run directory: {path.relative_to(run_dir)}")
        if path.is_file() and path.relative_to(run_dir).as_posix() != SUMS:
            found.append(path.relative_to(run_dir).as_posix())
    return found


def _hostnames():
    name = socket.gethostname()
    return {name, name.partition(".")[0]}


def _scrub_inputs(run_dir, run):
    """Rewrite raw files that contain sensitive text; return their names."""
    changed = []
    for name in JSON_INPUTS + LINE_INPUTS:
        value = run[name.partition(".")[0]]
        clean = redact.scrub_value(value, _hostnames())
        if clean != value:
            text = _dump(clean) if name in JSON_INPUTS else "".join(json.dumps(row) + "\n" for row in clean)
            _write(run_dir / name, text)
            changed.append(name)
    return changed


def _read_sums(run_dir):
    """Return ({name: digest}, problems) of the checksum list."""
    listed, problems = {}, []
    for line in (run_dir / SUMS).read_text(encoding="utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        if not separator or name in listed:
            problems.append(f"{SUMS}: malformed or repeated line")
        listed[name] = digest
    return listed, problems


def _is_sealed(run_dir):
    """Whether checksums exist. Raises EvidenceError when a raw file no longer matches them."""
    if not (run_dir / SUMS).exists():
        return False
    listed, _ = _read_sums(run_dir)
    changed = [name for name in JSON_INPUTS + LINE_INPUTS
               if not (run_dir / name).is_file() or _digest(run_dir / name) != listed.get(name)]
    if changed:
        raise EvidenceError(f"raw evidence differs from {SUMS}, refusing to rebuild the reports: {', '.join(changed)}")
    return True


def write_reports(run_dir):
    """Write every derived file, then the checksums. The first time, sensitive text in raw files is
    redacted in place; the names of files changed that way are returned under "redacted". Once
    checksums exist the raw files are never written again, and altered ones are refused."""
    run_dir = Path(run_dir)
    is_sealed = _is_sealed(run_dir)
    run = load_run(run_dir)
    redacted = [] if is_sealed else _scrub_inputs(run_dir, run)
    summary = build_summary(load_run(run_dir))
    models = charts.build_models(summary)
    outputs = {"summary.json": _dump(summary), "results.csv": render_csv(summary),
               "report.md": render_markdown(summary), "report.html": dashboard.render(summary, models),
               **{f"charts/{model['id']}.svg": charts.render_svg(model) for model in models}}
    (run_dir / "charts").mkdir(exist_ok=True)
    for name, text in outputs.items():
        redact.assert_clean(name, text)
        _write(run_dir / name, text)
    names = _files(run_dir)
    for name in names:
        redact.assert_clean(name, (run_dir / name).read_text(encoding="utf-8", errors="replace"))
    _write(run_dir / SUMS, "".join(f"{_digest(run_dir / name)}  {name}\n" for name in names))
    return {"files": [*names, SUMS], "redacted": redacted}


# --- verification --------------------------------------------------------------------------------

def _check_files(run_dir):
    listed, problems = _read_sums(run_dir)
    present = _files(run_dir)
    problems += [f"{name}: missing" for name in sorted({*listed, *JSON_INPUTS, *LINE_INPUTS, *OUTPUTS} - {*present})]
    problems += [f"{name}: not listed in {SUMS}" for name in present if name not in listed]
    problems += [f"{name}: checksum mismatch" for name in present
                 if name in listed and _digest(run_dir / name) != listed[name]]
    return problems + [f"{name}: contains sensitive text" for name in present
                       if redact.find((run_dir / name).read_text(encoding="utf-8", errors="replace"))]


def _check_counts(row):
    if row["status"] == "UNSUPPORTED" or (row["status"] != "VALID" and "attempted" not in row):
        return []
    counts = {name: row.get(name) for name in COUNTS}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return ["counts must be non-negative integers"]
    problems = ["successful differs from valid_ops"] if counts["successful"] != counts["valid_ops"] else []
    answered = sum(counts[name] for name in ("valid_ops", "http_errors", "incorrect_bodies", "unexpected_authz"))
    sent = sum(counts[name] for name in ("completed", "timeouts", "transport_errors"))
    if "realtime" not in row and (answered != counts["completed"] or sent != counts["attempted"]):
        problems.append("operation counts do not add up")
    if row["status"] == "VALID" and any(counts[n] for n in ("semantic_failures", "incorrect_bodies", "unexpected_authz")):
        problems.append("marked VALID despite incorrect results")
    return problems + _check_latency(row)


def _check_latency(row):
    latency, histogram = row.get("latency") or {}, row.get("histogram")
    problems = []
    if "realtime" not in row and latency.get("count") != row["valid_ops"]:
        problems.append("latency count differs from valid_ops")
    if histogram:
        if histogram_count(histogram) != latency.get("count"):
            problems.append("histogram count differs from latency count")
        if any(histogram_percentile(histogram, q) != latency.get(name) for name, q in PERCENTILES.items()):
            problems.append("percentiles do not match the histogram")
    return problems


def _check_plan(run):
    """The recorded trials must be exactly the planned ones, in the planned order."""
    plan = run["manifest"].get("plan") or {}
    planned = [trial.get("trial_id") for trial in plan.get("trials") or []]
    recorded = [row["trial_id"] for row in run["measurements"]]
    problems = []
    if not planned or plan.get("trial_count") != len(planned):
        problems.append("manifest.json: planned trials are missing or do not match trial_count")
    if planned != recorded:
        problems.append(f"manifest.json: planned trials differ from measurements.jsonl ({len(planned)} planned, "
                        f"{len(recorded)} recorded, {len(set(planned) ^ set(recorded))} without a counterpart)")
    return problems


def _check_outcome(run):
    """An intact directory of a failed or unfinished run is evidence, but not a verified result."""
    found = ((run["manifest"].get("status"), "COMPLETE", "manifest"), (run["validation"].get("status"), "PASS", "validation"))
    problems = [f"{name} status is {status}, not {wanted}" for status, wanted, name in found if status != wanted]
    bad = sum(row["status"] not in ("VALID", "UNSUPPORTED") for row in run["measurements"])
    if bad:
        problems.append(f"{bad} trials are not valid")
    return [f"run outcome: {problem}" for problem in problems]


def _check_run(run):
    manifest, measurements, resources = run["manifest"], run["measurements"], run["resources"]
    problems = [f"manifest.json: {name} must be false" for name in ("ranked_ready", "production_certified")
                if manifest.get(name) is not False]
    by_trial = {row["trial_id"]: row for row in resources}
    ids = {name: [row["trial_id"] for row in rows] for name, rows in
           (("measurements.jsonl", measurements), ("resources.jsonl", resources))}
    problems += [f"{name}: repeated trial_id" for name, values in ids.items() if len(set(values)) != len(values)]
    windows = {row["trial_id"]: row.get("window") for row in resources}
    problems += [f"{trial}: resources without a measurement" for trial in windows if trial not in ids["measurements.jsonl"]]
    for row in measurements:
        trial = row["trial_id"]
        problems += [f"{trial}: {problem}" for problem in _check_counts(row)]
        if row["status"] == "VALID" and trial not in windows:
            problems.append(f"{trial}: no resources row")
        expected = {"start_unix_ms": row.get("started_unix_ms"), "end_unix_ms": row.get("ended_unix_ms")}
        if row["status"] == "VALID" and trial in windows and windows[trial] != expected:
            problems.append(f"{trial}: resource window differs from the measured window")
        if row["status"] == "VALID":
            problems += [f"{trial}: marked VALID despite {reason}"
                         for reason in limiting_reasons(by_trial.get(trial, {}))]
    return problems


def verify_run(run_dir):
    """Return (ok, problems) for a finished run directory. Never modifies it.

    Problems that start with "run outcome:" mean that the files are what the run wrote, but the run
    itself did not succeed. All others mean that the evidence is damaged or inconsistent."""
    run_dir = Path(run_dir)
    try:
        problems = _check_files(run_dir)
        run = load_run(run_dir)
        problems += _check_run(run) + _check_plan(run) + _check_outcome(run)
        if _parse((run_dir / "summary.json").read_text(encoding="utf-8")) != json.loads(_dump(build_summary(run))):
            problems.append("summary.json: does not match the raw evidence")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return False, [f"unreadable run directory: {type(error).__name__}: {redact.scrub(str(error))}"]
    return not problems, problems
