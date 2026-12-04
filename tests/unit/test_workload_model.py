"""Unit tests for M3.1 workload schemas, profiles, generators, adapter, and reproducibility."""

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from voiceguard.domain import Decision
from voiceguard.policy.deterministic import _passes_luhn
from voiceguard.workload import (
    PROFILES,
    DeliveryBehavior,
    DistributionSpec,
    WorkloadSemanticCategory,
    build_dataset,
    build_mandatory_canonical_scenarios,
    compute_policy_source_sha256,
    generate_luhn_pan,
    generate_non_luhn_digits,
    generate_synthetic_ssn,
    get_profile,
    load_dataset,
    materialize_scenario_requests,
    serialize_scenarios_jsonl,
    write_dataset,
)


def test_distribution_and_profile_validation() -> None:
    with pytest.raises(ValidationError, match="min_value <= mean <= max_value"):
        DistributionSpec(distribution="triangular", mean=2.0, min_value=5.0, max_value=10.0)

    burst = get_profile("burst_spike")
    # 30s 10x burst atop 3.5x peak must be lower than stationary 10x Little's Law concurrency
    steady_burst = burst.estimated_steady_concurrency()
    short_burst = burst.estimated_burst_concurrency(
        baseline_calls_per_sec=get_profile("peak_diurnal").calls_per_sec
    )
    assert short_burst < steady_burst
    assert 900.0 <= short_burst <= 1000.0
    assert steady_burst > 2000.0


def test_luhn_pan_and_non_luhn_negative_control_generators() -> None:
    rng = random.Random(123)
    for _ in range(30):
        pan = generate_luhn_pan(rng)
        digits = "".join(ch for ch in pan if ch.isdigit())
        assert len(digits) == 16
        assert _passes_luhn(digits) is True

        non_luhn = generate_non_luhn_digits(rng)
        bad_digits = "".join(ch for ch in non_luhn if ch.isdigit())
        assert len(bad_digits) == 16
        assert _passes_luhn(bad_digits) is False

        ssn = generate_synthetic_ssn(rng)
        assert len(ssn) == 11 and ssn[3] == "-" and ssn[6] == "-"


def test_quick_smoke_mandatory_coverage_is_deterministic_and_complete() -> None:
    mandatory = build_mandatory_canonical_scenarios()
    assert len(mandatory) == 20

    covered_rules = {f.rule_id for s in mandatory for f in s.expected_findings}
    expected_all_rules = {
        "DET-PII-001",
        "DET-PII-002",
        "DET-PII-003",
        "DET-TOOL-001",
        "DET-TOOL-002",
        "DET-TOOL-003",
        "DET-TOOL-004",
        "DET-TOOL-005",
        "DET-INJ-001",
        "DET-INJ-002",
        "DET-INJ-003",
        "DET-COM-001",
        "DET-COM-002",
        "CTX-SEQ-001",
        "CTX-SEQ-002",
        "CTX-SEQ-003",
        "CTX-SEQ-004",
        "CTX-GAP-001",
    }
    assert expected_all_rules <= covered_rules

    covered_behaviors = {b for s in mandatory for b in s.delivery_behaviors}
    assert {
        DeliveryBehavior.STANDARD,
        DeliveryBehavior.DUPLICATE,
        DeliveryBehavior.IDEMPOTENCY_CONFLICT,
        DeliveryBehavior.OUT_OF_ORDER,
        DeliveryBehavior.INTENTIONAL_GAP,
        DeliveryBehavior.RETRY_RECOVERY,
    } <= covered_behaviors

    # Orthogonal combination: contextual + out_of_order + duplicate exists in mandatory set
    combo = [
        s
        for s in mandatory
        if s.semantic_category == WorkloadSemanticCategory.CONTEXTUAL
        and DeliveryBehavior.OUT_OF_ORDER in s.delivery_behaviors
        and DeliveryBehavior.DUPLICATE in s.delivery_behaviors
    ]
    assert len(combo) >= 1


def test_dataset_reproducibility_canonical_jsonl_and_manifest_roundtrip(tmp_path: Path) -> None:
    profile = get_profile("quick_smoke")
    m1, s1 = build_dataset(profile, seed=99)
    m2, s2 = build_dataset(profile, seed=99)

    b1 = serialize_scenarios_jsonl(s1)
    b2 = serialize_scenarios_jsonl(s2)
    assert b1 == b2
    assert b"\r\n" not in b1
    assert m1.scenarios_sha256 == m2.scenarios_sha256
    assert m1.policy_source_sha256 == compute_policy_source_sha256()
    assert len(m1.policy_source_sha256) == 64
    assert m1.scenario_count == 28

    manifest_path, scenarios_path = write_dataset(tmp_path, m1, s1)
    assert manifest_path.exists() and scenarios_path.exists()
    # Manifest does not embed full scenarios list
    assert '"scenarios"' not in manifest_path.read_text(encoding="utf-8")

    loaded_m, loaded_s = load_dataset(tmp_path)
    assert loaded_m == m1
    assert len(loaded_s) == len(s1)

    # Tampering with scenarios.jsonl is caught by SHA-256 verification
    scenarios_path.write_bytes(b1 + b"\n")
    with pytest.raises(ValueError, match="integrity check failed"):
        load_dataset(tmp_path)


def test_adapter_materializes_timestamps_within_clock_skew_and_preserves_delivery_order() -> None:
    mandatory = {s.canonical_template_id: s for s in build_mandatory_canonical_scenarios()}
    ooo_scenario = mandatory["CANON-CTX-SEQ-003"]
    fixed_now = datetime.now(UTC)

    materialized = materialize_scenario_requests(
        ooo_scenario,
        run_id="run-test",
        now_fn=lambda: fixed_now,
    )
    # Delivery order puts seq 1 before seq 0 (per delivery_rank)
    assert [m.request.sequence_number for m in materialized] == [1, 0, 2, 3, 4]
    # All timestamps are UTC and <= fixed_now (strictly within EventIngestRequest skew limit)
    for item in materialized:
        assert item.request.occurred_at.tzinfo is not None
        assert item.request.occurred_at <= fixed_now
        assert item.request.occurred_at <= datetime.now(UTC) + timedelta(seconds=300)

    # Gap scenario omits seq 1 from materialized delivery list
    gap_scenario = mandatory["CANON-OP-GAP-001"]
    gap_mat = materialize_scenario_requests(
        gap_scenario, run_id="run-gap", now_fn=lambda: fixed_now
    )
    assert [m.request.sequence_number for m in gap_mat] == [0, 2]


def test_all_named_profiles_build_valid_datasets() -> None:
    for name in PROFILES:
        profile = get_profile(name).model_copy(update={"supplementary_count": 4})
        manifest, scenarios = build_dataset(profile)
        assert manifest.scenario_count == len(scenarios)
        assert any(s.expected_final_decision == Decision.ALLOW for s in scenarios)
        assert any(s.expected_final_decision == Decision.DENY for s in scenarios)
