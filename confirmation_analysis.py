"""Analysis of the final ten-trial confirmation (Query, 250 RPS, five matched pairs).

Classification is descriptive. With five pairs the exact two-sided sign test cannot fall below
p = 0.0625, so no result here is statistical proof. The labels are:
  SUPPORTED_WITHIN_TESTED_SCOPE  every candidate pair beats the baseline pair (sign test all five)
                                 and the median change is at least 10 % (improvement or regression)
  DIRECTIONAL_EVIDENCE           candidate pairs fully separated from baseline, median change >= 5 %
  NO_MEASURABLE_CHANGE           ranges overlap and |median change| < 5 %
  INCONCLUSIVE                   anything else
"""
import statistics

MIN_EFFECT = 5.0
STRONG_EFFECT = 10.0


def percent_change(baseline, candidate):
    if baseline == 0:
        raise ValueError("baseline is zero; percent change undefined")
    return (candidate - baseline) / baseline * 100.0


def sign_test_two_sided(wins, pairs):
    """Exact two-sided sign test p-value for `wins` of `pairs` in one direction (no ties)."""
    from math import comb
    tail = sum(comb(pairs, k) for k in range(0, min(wins, pairs - wins) + 1)) / 2 ** pairs
    return min(1.0, 2 * tail)


def classify(baseline_values, candidate_values, lower_is_better=True):
    """Descriptive label for one metric. Values are one per pair, in pair order."""
    if len(baseline_values) != len(candidate_values) or not baseline_values:
        raise ValueError("paired values must be equal-length and non-empty")
    change = percent_change(statistics.median(baseline_values), statistics.median(candidate_values))
    pairs = len(baseline_values)
    sign = 1 if lower_is_better else -1
    favourable = sum(1 for b, c in zip(baseline_values, candidate_values) if sign * (c - b) < 0)
    adverse = sum(1 for b, c in zip(baseline_values, candidate_values) if sign * (c - b) > 0)
    fav_separated = favourable == pairs and (max(candidate_values) < min(baseline_values)
                                             if lower_is_better else min(candidate_values) > max(baseline_values))
    adv_separated = adverse == pairs and (min(candidate_values) > max(baseline_values)
                                          if lower_is_better else max(candidate_values) < min(baseline_values))
    overlap = not (fav_separated or adv_separated)
    if adv_separated and abs(change) >= MIN_EFFECT:
        label = "REGRESSION_REQUIRING_INVESTIGATION"
    elif fav_separated and abs(change) >= STRONG_EFFECT:
        label = "SUPPORTED_WITHIN_TESTED_SCOPE"
    elif fav_separated and abs(change) >= MIN_EFFECT:
        label = "DIRECTIONAL_EVIDENCE"
    elif overlap and abs(change) < MIN_EFFECT:
        label = "NO_MEASURABLE_CHANGE"
    else:
        label = "INCONCLUSIVE"
    return {"median_change_percent": round(change, 2), "favourable_pairs": favourable, "adverse_pairs": adverse,
            "pairs": pairs, "sign_test_p_two_sided": round(sign_test_two_sided(favourable, pairs), 4),
            "label": label}
