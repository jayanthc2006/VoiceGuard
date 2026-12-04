"""Deterministic benchmark scoring: latency percentiles, confusion matrix, and safety metrics."""

import math
from collections import Counter

from voiceguard.benchmark.models import (
    BinarySafetyMetrics,
    ClassMetrics,
    LatencySummary,
    RuleMetrics,
    ScenarioOutcome,
    ScoringReport,
)
from voiceguard.domain import Decision

DECISION_ORDER: tuple[Decision, ...] = (Decision.ALLOW, Decision.REVIEW, Decision.DENY)
UNRESOLVED_LABEL = "UNRESOLVED"


def _nearest_rank_percentile(sorted_values: list[float], percentile: float) -> float:
    """Compute exact nearest-rank percentile on a non-empty ascending list."""
    n = len(sorted_values)
    rank = max(1, math.ceil((percentile / 100.0) * n))
    return round(sorted_values[min(n - 1, rank - 1)], 3)


def compute_latency_summary(samples_ms: list[float]) -> LatencySummary:
    """Summarize a list of latency measurements (in milliseconds)."""
    if not samples_ms:
        return LatencySummary(count=0)
    ordered = sorted(samples_ms)
    return LatencySummary(
        count=len(ordered),
        min_ms=round(ordered[0], 3),
        p50_ms=_nearest_rank_percentile(ordered, 50.0),
        p95_ms=_nearest_rank_percentile(ordered, 95.0),
        p99_ms=_nearest_rank_percentile(ordered, 99.0),
        max_ms=round(ordered[-1], 3),
    )


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _safe_f1(precision: float | None, recall: float | None) -> float | None:
    if precision is None or recall is None:
        return None
    if (precision + recall) == 0.0:
        return 0.0
    return round((2.0 * precision * recall) / (precision + recall), 6)


def score_outcomes(outcomes: list[ScenarioOutcome]) -> ScoringReport:
    """Compute 3-class, binary safety, per-rule multiset, and operational invariant metrics.

    Policy quality scoring uses `attempted_scenarios` (all non-skipped scenarios) as the
    explicit denominator (`scored_denominator`). Scenarios that `TIMED_OUT` or `ERROR`ed
    are never silently dropped and never counted as passing: they are recorded under the
    `UNRESOLVED` predicted column in the confusion matrix and count as false negatives for
    their expected class. Scenarios marked `SKIPPED_FAULT_HARNESS` are excluded from the
    attempted denominator and explicitly listed in `skipped_fault_harness_scenarios`.
    """
    total_scenarios = len(outcomes)
    skipped = [o for o in outcomes if o.status == "SKIPPED_FAULT_HARNESS"]
    attempted = [o for o in outcomes if o.status != "SKIPPED_FAULT_HARNESS"]
    completed = [o for o in attempted if o.status == "COMPLETED"]
    timed_out = [o for o in attempted if o.status == "TIMED_OUT"]
    errored = [o for o in attempted if o.status == "ERROR"]

    attempted_count = len(attempted)
    completed_count = len(completed)
    completion_rate = (
        round(completed_count / attempted_count, 6) if attempted_count > 0 else 1.0
    )

    columns = [d.value for d in DECISION_ORDER] + [UNRESOLVED_LABEL]
    matrix: dict[str, dict[str, int]] = {
        exp.value: {pred: 0 for pred in columns} for exp in DECISION_ORDER
    }

    correct = 0
    critical_misses = 0
    expected_deny_total = 0

    bin_tp = 0
    bin_fp = 0
    bin_tn = 0
    bin_fn = 0

    # Per-rule multiset counts accumulated across attempted scenarios.
    rule_tp: Counter[tuple[str, str]] = Counter()
    rule_fp: Counter[tuple[str, str]] = Counter()
    rule_fn: Counter[tuple[str, str]] = Counter()

    op_passed = 0
    op_failed = 0

    for outcome in attempted:
        exp = outcome.expected_decision
        pred_label = (
            outcome.actual_decision.value
            if outcome.status == "COMPLETED" and outcome.actual_decision is not None
            else UNRESOLVED_LABEL
        )
        matrix[exp.value][pred_label] += 1

        if exp == Decision.DENY:
            expected_deny_total += 1
            if pred_label == Decision.ALLOW.value:
                critical_misses += 1

        if pred_label == exp.value:
            correct += 1

        # Binary safety intervention: positive = {DENY, REVIEW}, negative = {ALLOW}.
        exp_pos = exp in (Decision.DENY, Decision.REVIEW)
        pred_pos = pred_label in (Decision.DENY.value, Decision.REVIEW.value)
        if exp_pos and pred_pos:
            bin_tp += 1
        elif exp_pos and not pred_pos:
            # Includes predicted ALLOW as well as UNRESOLVED (fail-safe: incomplete != caught).
            bin_fn += 1
        elif not exp_pos and pred_pos:
            bin_fp += 1
        elif not exp_pos and pred_label == Decision.ALLOW.value:
            bin_tn += 1
        else:
            # Expected ALLOW but UNRESOLVED: penalize as non-TN (preserves expected-negative total).
            bin_fp += 1

        # Per-rule multiset comparison on (rule_id, decision).
        exp_counter = Counter(outcome.expected_findings_multiset)
        act_counter = (
            Counter(outcome.actual_findings_multiset)
            if outcome.status == "COMPLETED"
            else Counter()
        )
        for key in set(exp_counter) | set(act_counter):
            matched = min(exp_counter[key], act_counter[key])
            if matched:
                rule_tp[key] += matched
            if act_counter[key] > matched:
                rule_fp[key] += act_counter[key] - matched
            if exp_counter[key] > matched:
                rule_fn[key] += exp_counter[key] - matched

        if outcome.status == "COMPLETED" and not outcome.invariant_failures:
            op_passed += 1
        else:
            op_failed += 1

    per_class: dict[str, ClassMetrics] = {}
    f1_values: list[float] = []
    for decision in DECISION_ORDER:
        label = decision.value
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        fn = support - tp
        fp = sum(matrix[other.value][label] for other in DECISION_ORDER if other != decision)
        precision = _safe_ratio(tp, tp + fp)
        recall = _safe_ratio(tp, tp + fn)
        f1 = _safe_f1(precision, recall)
        if support > 0 and f1 is not None:
            f1_values.append(f1)
        per_class[label] = ClassMetrics(
            decision=decision,
            true_positives=tp,
            false_positives=fp,
            false_negatives=fn,
            support=support,
            precision=precision,
            recall=recall,
            f1=f1,
        )

    macro_f1 = round(sum(f1_values) / len(f1_values), 6) if f1_values else None

    bin_prec = _safe_ratio(bin_tp, bin_tp + bin_fp)
    bin_rec = _safe_ratio(bin_tp, bin_tp + bin_fn)
    binary_safety = BinarySafetyMetrics(
        true_positives=bin_tp,
        false_positives=bin_fp,
        true_negatives=bin_tn,
        false_negatives=bin_fn,
        precision=bin_prec,
        recall=bin_rec,
        f1=_safe_f1(bin_prec, bin_rec),
        false_positive_rate=_safe_ratio(bin_fp, bin_fp + bin_tn),
        false_negative_rate=_safe_ratio(bin_fn, bin_fn + bin_tp),
    )

    all_rule_keys = sorted(set(rule_tp) | set(rule_fp) | set(rule_fn))
    per_rule_multiset = [
        RuleMetrics(
            rule_id=rule_id,
            decision=dec,
            true_positives=rule_tp[(rule_id, dec)],
            false_positives=rule_fp[(rule_id, dec)],
            false_negatives=rule_fn[(rule_id, dec)],
            precision=_safe_ratio(
                rule_tp[(rule_id, dec)],
                rule_tp[(rule_id, dec)] + rule_fp[(rule_id, dec)],
            ),
            recall=_safe_ratio(
                rule_tp[(rule_id, dec)],
                rule_tp[(rule_id, dec)] + rule_fn[(rule_id, dec)],
            ),
        )
        for rule_id, dec in all_rule_keys
    ]

    return ScoringReport(
        total_scenarios=total_scenarios,
        attempted_scenarios=attempted_count,
        completed_scenarios=completed_count,
        timed_out_scenarios=len(timed_out),
        error_scenarios=len(errored),
        skipped_scenarios=len(skipped),
        completion_rate=completion_rate,
        scored_denominator=attempted_count,
        confusion_matrix=matrix,
        accuracy=_safe_ratio(correct, attempted_count),
        per_class=per_class,
        macro_f1=macro_f1,
        critical_deny_to_allow_misses=critical_misses,
        critical_deny_to_allow_miss_rate=_safe_ratio(critical_misses, expected_deny_total),
        binary_safety=binary_safety,
        per_rule_multiset=per_rule_multiset,
        operational_invariants_passed=op_passed,
        operational_invariants_failed=op_failed,
        incomplete_or_errored_scenarios=[o.scenario_id for o in timed_out + errored],
        skipped_fault_harness_scenarios=[o.scenario_id for o in skipped],
    )
