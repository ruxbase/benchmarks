"""Matched local-LAN diagnostic campaign: trial plan, budget and metric helpers.

Pure functions only. Execution (restore, k6, sampling) lives in lan_runner.py.
54 measured trials: 3 workloads x 3 rates x 3 repetitions x 2 revisions, 10 s each.
The measured budget is 540 s and is capped at the separate 600 s diagnostic budget.
Order alternates per repetition so neither revision always runs first.
"""

WORKLOADS = ("read", "query", "mixed")
RATES = (100, 250, 500)
REPETITIONS = (1, 2, 3)
REVISIONS = ("baseline", "candidate")
TRIAL_SECONDS = 10
MEASURED_BUDGET_SECONDS = 600
EXPECTED_TRIALS = 54


def _order(repetition):
    """Odd repetitions run baseline first, even repetitions run candidate first."""
    return ("baseline", "candidate") if repetition % 2 == 1 else ("candidate", "baseline")


MIXED_CAP_RATE = 10
EXECUTABLE_RATES = {"read": RATES, "query": RATES, "mixed": (MIXED_CAP_RATE,)}


def build_plan(rates_by_workload):
    plan = []
    for repetition in REPETITIONS:
        for workload in WORKLOADS:
            for rate in rates_by_workload[workload]:
                for position, revision in enumerate(_order(repetition), start=1):
                    plan.append({"index": 0, "workload": workload, "rate": rate,
                                 "repetition": repetition, "position": position,
                                 "revision": revision, "seconds": TRIAL_SECONDS})
    for index, trial in enumerate(plan, start=1):
        trial["index"] = index
    return plan


def trial_plan():
    """The owner's 54-trial matrix. Mixed at 100/250/500 RPS is not executable under the
    current mutation contract (see executable_plan)."""
    return build_plan({workload: RATES for workload in WORKLOADS})


def executable_plan():
    """Read and Query at 100/250/500 RPS, and Mixed at the existing 10 RPS mutation cap."""
    return build_plan(EXECUTABLE_RATES)


def validate_budget(plan):
    total = sum(t["seconds"] for t in plan)
    if total > MEASURED_BUDGET_SECONDS:
        raise ValueError(f"measured time {total}s exceeds the separate {MEASURED_BUDGET_SECONDS} s budget")
    if not 0 < len(plan) <= EXPECTED_TRIALS:
        raise ValueError(f"plan has {len(plan)} trials; at most {EXPECTED_TRIALS} are allowed")


def parse_cpu_stat(text):
    """Parse a cgroup v2 cpu.stat file into integer microsecond counters."""
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key in ("usage_usec", "user_usec", "system_usec"):
            fields[key] = int(value)
    return fields


def parse_io_stat(text):
    """Sum a cgroup v2 io.stat file over all devices."""
    total = {"rbytes": 0, "wbytes": 0, "rios": 0, "wios": 0}
    for line in text.splitlines():
        for pair in line.split()[1:]:
            key, _, value = pair.partition("=")
            if key in total:
                total[key] += int(value)
    return total


def cpu_seconds_per_success(cpu_usec, successes):
    """CPU time per successful request, in seconds."""
    if successes <= 0:
        raise ValueError("no successful requests; CPU per successful request is undefined")
    return cpu_usec / 1_000_000 / successes
