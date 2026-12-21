"""Final controlled confirmation: Query at 250 RPS, 5 matched pairs of 10 s trials (100 s).

Order is predeclared: pairs 1, 3 and 5 run baseline first, pairs 2 and 4 run candidate first.
Five pairs cannot be split evenly, so baseline leads in three pairs and candidate in two; this is
stated in the report. The 10-trial plan uses 100 s of the 110 s remaining measured budget,
which leaves the owner's final 10 s reserve unused.
"""

CONFIRMATION_RATE = 250
CONFIRMATION_WORKLOAD = "query"
CONFIRMATION_PAIRS = 5
TRIAL_SECONDS = 10
PRIOR_MEASURED_SECONDS = 490
MEASURED_BUDGET_SECONDS = 600


def pair_order(pair):
    return ("baseline", "candidate") if pair % 2 == 1 else ("candidate", "baseline")


def build_confirmation_plan():
    plan = []
    for pair in range(1, CONFIRMATION_PAIRS + 1):
        for position, revision in enumerate(pair_order(pair), start=1):
            plan.append({"index": len(plan) + 1, "workload": CONFIRMATION_WORKLOAD,
                         "rate": CONFIRMATION_RATE, "repetition": pair, "position": position,
                         "revision": revision, "seconds": TRIAL_SECONDS})
    return plan


def validate_confirmation_budget(plan):
    """The whole ledger must stay within the owner's measured budget, not just this plan."""
    total = sum(t["seconds"] for t in plan)
    if PRIOR_MEASURED_SECONDS + total > MEASURED_BUDGET_SECONDS:
        raise ValueError("confirmation would exceed the remaining measured budget")
    if len(plan) != 2 * CONFIRMATION_PAIRS:
        raise ValueError("confirmation requires exactly ten trials")
    return total
