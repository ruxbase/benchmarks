"""The `./ruxbench` command line. Exit codes: 0 ok, 1 failed run or check, 2 bad configuration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from bench import ROOT
from singlehost import profiles

DEFAULT_OUTPUT = "results/single-host"
RUN_COMMANDS = ("quick", "standard", "extended", "run", "seed", "compare")
FAILURE_EXIT = 1
USAGE_EXIT = 2


def _int_list(text: str) -> list[int]:
    try:
        return [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("expected comma separated integers") from None


def _add_plan_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", default="ruxbase", choices=("ruxbase",))
    parser.add_argument("--topology", default="single-host", choices=("single-host",))
    parser.add_argument("--revision", help="full engine commit id; default is the locked one")
    parser.add_argument("--source-lock", help="selected source lock; default is the canonical lock")
    parser.add_argument("--checkout", help="existing clean engine checkout")
    parser.add_argument("--postgres", help="digest-pinned PostgreSQL image override")
    parser.add_argument("--dataset", type=int)
    parser.add_argument("--concurrency", type=_int_list, help="comma separated")
    parser.add_argument("--requests", type=int, help="fixed request count model")
    parser.add_argument("--duration", type=int, help="seconds per trial")
    parser.add_argument("--rate", type=int, help="fixed arrival rate per second (open loop)")
    parser.add_argument("--runs", type=int, help="repetitions")
    parser.add_argument("--scenario", action="append", help="repeatable or comma separated")
    parser.add_argument("--resource-profile", default="standard")
    parser.add_argument("--max-measured-seconds", type=int)
    parser.add_argument("--output", default=DEFAULT_OUTPUT)
    parser.add_argument("--mode", default="auto", choices=("auto", "native", "fast", "cached"),
                        help="how to obtain the dataset")
    parser.add_argument("--workers", type=int, choices=(1, 2, 4, 8), help="seeding concurrency")
    parser.add_argument("--batch-size", type=int, choices=range(25, 501), metavar="25..500",
                        help="records per seeding batch")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep", action="store_true", help="leave the disposable stack running")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ruxbench", description="Single-host Ruxbase benchmarks "
                                     "(diagnostic only, never ranked).")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="check host prerequisites")
    doctor.add_argument("--resource-profile", default="standard")
    doctor.add_argument("--format", choices=("text", "json"), default="text")
    plan = sub.add_parser("plan", help="show what a run would do")
    plan.add_argument("--profile", default="quick", choices=("quick", "standard", "extended"))
    plan.add_argument("--format", choices=("text", "json"), default="text")
    _add_plan_options(plan)
    for name in RUN_COMMANDS:
        command = sub.add_parser(name)
        _add_plan_options(command)
        if name in ("run", "seed"):
            command.add_argument("--profile", default="extended",
                                 choices=("quick", "standard", "extended"))
        if name == "compare":
            command.add_argument("--profile", default="quick",
                                 choices=("quick", "standard", "extended"))
            command.add_argument("--baseline", required=True)
            command.add_argument("--candidate", required=True)
            command.add_argument("--throughput-threshold-pct", type=float, default=5.0)
            command.add_argument("--latency-threshold-pct", type=float, default=10.0)
    for name in ("report", "verify"):
        command = sub.add_parser(name)
        command.add_argument("run_dir", nargs="?", help="default: newest run under --output")
        command.add_argument("--output", default=DEFAULT_OUTPUT)
    store = sub.add_parser("cache", help="inspect the persistent dataset cache (JSON)")
    store.add_argument("action", choices=("list", "inspect", "verify", "prune", "invalidate", "stats"))
    store.add_argument("--dataset", type=int)
    store.add_argument("--dry-run", action="store_true", help="the default for prune and invalidate")
    store.add_argument("--apply", action="store_true", help="let prune or invalidate delete what it lists")
    store.add_argument("--key", help="the entry to invalidate, from `cache list`")
    clean = sub.add_parser("cleanup", help="remove only resources created by ruxbench")
    clean.add_argument("--dry-run", action="store_true")
    research = sub.add_parser("research", help="existing high-integrity research path")
    research.add_argument("args", nargs=argparse.REMAINDER, help="passed to competitive_runner.py")
    return parser


def plan_from_args(args: argparse.Namespace) -> dict:
    profile = getattr(args, "profile", args.command)
    scenarios = (None if args.scenario is None
                 else [s for item in args.scenario for s in item.split(",") if s])
    if args.command == "seed" and profile == "extended" and scenarios is None:
        # Seeding needs no workload choice: prepare Quick's, other runs derive from the base data.
        scenarios = list(profiles.load_config()["profiles"]["quick"]["scenarios"])
    arms = None
    if args.command == "compare":
        arms = {"baseline": args.baseline, "candidate": args.candidate}
        profiles.require(args.revision is None,
                         "compare takes --baseline and --candidate, not --revision")
    revision = args.revision
    if args.checkout and revision is None and not arms:
        from singlehost import source
        revision = source.checkout_revision(args.checkout)
    return profiles.compile_plan(
        profile, revision=revision, source_lock=args.source_lock,
        resource_profile=args.resource_profile, max_measured_seconds=args.max_measured_seconds,
        arms=arms, scenarios=scenarios, dataset=args.dataset,
        concurrency=args.concurrency, duration=args.duration, requests=args.requests,
        rate=args.rate, repetitions=args.runs)


def render_plan(plan: dict) -> str:
    req = plan["resource_requirements"]
    lines = [
        f"profile: {plan['profile']} (diagnostic only, ranked_ready=false)",
        f"workloads: {', '.join(plan['workloads'])}",
        f"source revision: {plan['source']['revision']}",
        f"dataset: {plan['dataset']} primary records",
        f"concurrency: {', '.join(map(str, plan['concurrency']))}",
        f"trials: {plan['trial_count']}",
        f"measured seconds: {plan['measured_seconds']} (budget {plan['max_measured_seconds']})",
        f"warm-up seconds: {plan['total_warmup_seconds']}",
        f"estimated setup: {json.dumps(plan['estimated_setup'])}",
        f"resources: {req['cpus']} CPUs, {req['memory_mib']} MiB",
        f"output files: {', '.join(plan['output_files'])}",
    ]
    if plan["arms"]:
        lines.insert(3, f"compare: {plan['arms']['baseline']} -> {plan['arms']['candidate']}")
    return "\n".join(lines)


def warn_few_runs(plan: dict) -> None:
    if plan["arms"] and plan["repetitions"] < profiles.MINIMUM_PAIRS:
        print(f"warning: {plan['repetitions']} run(s) per revision; every verdict will be "
              f"INSUFFICIENT_DATA below {profiles.MINIMUM_PAIRS} (use --runs; the standard profile "
              "has room for 3)", file=sys.stderr)


def latest_run(output: str) -> Path:
    runs = sorted((p.parent for p in Path(output).glob("*/manifest.json")),
                  key=lambda p: (p / "manifest.json").stat().st_mtime)
    profiles.require(runs, "no run found; pass the run directory")
    return runs[-1]


def cmd_doctor(args: argparse.Namespace) -> int:
    from singlehost import topology
    result = topology.doctor(args.resource_profile)
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for check in result["checks"]:
            print(f"{check['status']:9} {check['name']}: {check['detail']}")
        print(f"status: {result['status']}")
    return FAILURE_EXIT if result["status"] == "FAIL" else 0


def cmd_plan(args: argparse.Namespace) -> int:
    plan = plan_from_args(args)
    print(json.dumps(plan, indent=2) if args.format == "json" else render_plan(plan))
    return 0


def cmd_execute(args: argparse.Namespace) -> int:
    plan = plan_from_args(args)
    warn_few_runs(plan)
    if args.dry_run:
        print(render_plan(plan))
        return 0
    from singlehost import runner
    options = {"output": args.output, "checkout": args.checkout, "source_lock": args.source_lock,
               "postgres": args.postgres, "keep": args.keep, "mode": args.mode,
               "workers": args.workers, "batch_size": args.batch_size}
    if args.command == "compare":
        options["thresholds"] = {"throughput_pct": args.throughput_threshold_pct,
                                 "latency_pct": args.latency_threshold_pct}
    if args.command == "seed":
        options["seed_only"] = True
    run_dir = Path(runner.run(plan, options))
    print(f"run directory: {run_dir}")
    if args.command == "seed":
        return 0
    status = json.loads((run_dir / "manifest.json").read_text())["status"]
    validation = json.loads((run_dir / "validation.json").read_text())["status"]
    print(f"status: {status}, validation: {validation}")
    return 0 if (status, validation) == ("COMPLETE", "PASS") else FAILURE_EXIT


def cmd_report(args: argparse.Namespace) -> int:
    from singlehost import report
    run_dir = Path(args.run_dir) if args.run_dir else latest_run(args.output)
    report.write_reports(run_dir)
    print(f"report: {run_dir / 'report.html'}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from singlehost import report
    run_dir = Path(args.run_dir) if args.run_dir else latest_run(args.output)
    ok, problems = report.verify_run(run_dir)
    for problem in problems:
        print(problem)
    print(f"{'VERIFIED' if ok else 'VERIFICATION FAILED'}: {run_dir}")
    return 0 if ok else FAILURE_EXIT


def cmd_cache(args: argparse.Namespace) -> int:
    from singlehost import cache, cache_stats
    from singlehost.proc import cache_home
    home = cache_home()
    if args.action == "list":
        result = cache.list_entries(home)
    elif args.action == "inspect":
        profiles.require(args.dataset, "inspect needs --dataset")
        result = cache.inspect(home, args.dataset)
    elif args.action == "stats":
        result = cache_stats.totals(home)
    elif args.action == "verify":
        result = cache.verify(home, args.dataset)
    else:  # prune and invalidate take the host lock themselves.
        profiles.require(not (args.apply and args.dry_run), "choose --apply or --dry-run")
        if args.action == "prune":
            result = cache.prune(home, dry_run=not args.apply)
        else:
            profiles.require(args.key, "invalidate needs --key")
            result = cache.invalidate(home, args.key, dry_run=not args.apply)
    print(json.dumps(result, indent=2, sort_keys=True))
    failed = args.action == "verify" and not all(row["ok"] for row in result)
    return FAILURE_EXIT if failed else 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    from singlehost import topology
    print(json.dumps(topology.cleanup(dry_run=args.dry_run), indent=2, sort_keys=True))
    return 0


def cmd_research(args: argparse.Namespace) -> int:
    """Delegate unchanged, so the research path keeps its own admission requirements."""
    forwarded = [a for a in args.args if a != "--"] or ["--help"]
    return subprocess.run([sys.executable, str(ROOT / "competitive_runner.py"), *forwarded],
                          check=False).returncode


HANDLERS = {"doctor": cmd_doctor, "plan": cmd_plan, "report": cmd_report, "verify": cmd_verify,
            "cleanup": cmd_cleanup, "cache": cmd_cache, "research": cmd_research,
            **{name: cmd_execute for name in RUN_COMMANDS}}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return HANDLERS[args.command](args)
    except profiles.ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return USAGE_EXIT
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return FAILURE_EXIT
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # Details can carry paths or server output; report the class and our own message only.
        detail = str(exc) if type(exc).__module__.startswith("singlehost") else ""
        print(f"failed: {type(exc).__name__} {detail}".rstrip(), file=sys.stderr)
        return FAILURE_EXIT
