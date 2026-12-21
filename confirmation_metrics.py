"""Per-trial metrics and paired comparison for the final confirmation run (read-only over the run root)."""
import json
import sys
from pathlib import Path

import confirmation_analysis as ca
import lan_report as rep
import lan_runner as lr

APP = lr.CONFIG["app_containers"]
METRICS = {"p50": ("latency_ms", "p(50)"), "p95": ("latency_ms", "p(95)"), "p99": ("latency_ms", "p(99)")}


def postgres_prefix(samples, app):
    others = sorted({r["container"] for r in samples} - {app})
    if len(others) != 1:
        raise ValueError("expected exactly one non-app container in the samples")
    return others[0]


def trial_metrics(root, record):
    k6 = record["k6_trial"]
    samples = lr.read_samples(root / "samples" / f"{record['sampler']['name']}.jsonl")
    rev = record["revision"]
    pg = postgres_prefix(samples, APP[rev])
    m = rep.window_metrics(samples, k6["measurement_window"], APP[rev], pg, k6["counts"]["valid"])
    out = {"index": record["index"], "revision": rev, "pair": record["repetition"], "position": record["position"],
           "valid": k6["counts"]["valid"], "dropped": k6["counts"]["dropped"], "errors": k6["error_fraction"],
           "generator": record.get("generator_k6_cpu"), "ex02": record["ex02"]["status"],
           "stages_seconds": record["stages_seconds"], "clock": record["clock"]}
    for name, (group, key) in METRICS.items():
        out[name] = k6[group][key]
    out.update({k: m[k] for k in m})
    return out


def main(argv):
    root = Path(argv[1])
    records = json.loads((root / "results.json").read_text())
    rows = [trial_metrics(root, r) for r in records]
    comparisons = {}
    for field in ("p50", "p95", "p99", "app_cpu_cores", "postgres_cpu_cores", "cpu_seconds_per_success"):
        base = [next(r[field] for r in rows if r["pair"] == p and r["revision"] == "baseline") for p in range(1, 6)]
        cand = [next(r[field] for r in rows if r["pair"] == p and r["revision"] == "candidate") for p in range(1, 6)]
        comparisons[field] = {"baseline": base, "candidate": cand, **ca.classify(base, cand)}
    out = {"trials": rows, "comparisons": comparisons}
    (root / "confirmation-analysis.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: {kk: v[kk] for kk in ("median_change_percent", "favourable_pairs", "sign_test_p_two_sided", "label")}
                      for k, v in comparisons.items()}, indent=1))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
