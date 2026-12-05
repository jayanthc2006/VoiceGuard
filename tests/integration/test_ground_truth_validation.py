"""Offline integration tests evaluating real FailClosedPolicyCoordinator against independent labels.

IMPORTANT: Expected labels in `src/voiceguard/workload/` are authored independently.
Any mismatch here indicates a genuine policy-engine or dataset defect and must fail
the test rather than rewriting expected labels.

Scenarios with `requires_live_runtime=True` (gap reconciliation, HTTP 409 conflicts,
and worker retry/DEAD_LETTER faults) are explicitly skipped here and deferred to M3.2
live PostgreSQL/API/worker verification.
"""

import uuid

from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Decision, EventType
from voiceguard.policy import (
    DEFAULT_POLICY_CONFIG,
    FailClosedPolicyCoordinator,
    PolicyContext,
    compute_canonical_sha256,
)
from voiceguard.security import PRODUCER_IDENTITY_VERIFIER, PRODUCER_TOOL_RUNNER
from voiceguard.workload import (
    GroundTruthScenario,
    build_dataset,
    get_profile,
    materialize_scenario_requests,
)


def _active_policy() -> PolicyVersion:
    return PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v1.0.0",
        is_active=True,
        is_critical=True,
        config_json=DEFAULT_POLICY_CONFIG,
        config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
    )


def _evaluate_scenario_offline(
    coordinator: FailClosedPolicyCoordinator,
    policy: PolicyVersion,
    scenario: GroundTruthScenario,
) -> tuple[Decision, list[tuple[int, str, Decision, bool]]]:
    """Run ordered scenario events through the real FailClosedPolicyCoordinator."""
    call_decision = Decision.ALLOW
    observed_findings: list[tuple[int, str, Decision, bool]] = []
    history: list[dict] = []

    for ev in scenario.events:
        ctx = PolicyContext(
            external_call_id=scenario.scenario_id,
            sequence_number=ev.sequence_number,
            event_type=ev.event_type,
            actor=ev.actor,
            payload=ev.payload,
            history=tuple(history),
        )
        res = coordinator.evaluate(ctx, policy)
        call_decision = Decision.merge(call_decision, res.decision)

        has_critical_deny = any(
            f.decision == Decision.DENY and f.is_critical for f in res.findings
        )
        for f in res.findings:
            observed_findings.append((ev.sequence_number, f.rule_id, f.decision, f.is_critical))

        producer_id: str | None = None
        producer_authenticated = False
        if ev.event_type == EventType.SYSTEM_EVENT and ev.payload.get("identity_verified") is True:
            producer_id = PRODUCER_IDENTITY_VERIFIER
            producer_authenticated = True
        elif ev.event_type == EventType.TOOL_RESULT:
            producer_id = PRODUCER_TOOL_RUNNER
            producer_authenticated = True
        history.append(
            {
                "sequence_number": ev.sequence_number,
                "event_type": ev.event_type.value,
                "actor": ev.actor.value,
                "payload": ev.payload,
                "event_decision": res.decision.value,
                "has_critical_deny": has_critical_deny,
                "producer_id": producer_id,
                "producer_authenticated": producer_authenticated,
            }
        )

    return call_decision, observed_findings


def test_quick_smoke_independent_labels_match_real_policy_engine() -> None:
    profile = get_profile("quick_smoke")
    _manifest, scenarios = build_dataset(profile, seed=42)

    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    policy = _active_policy()

    offline_checked = 0
    live_only = 0

    for scenario in scenarios:
        # Every deliverable event in EVERY scenario must validate through EventIngestRequest
        materialized = materialize_scenario_requests(scenario, run_id="gt-check")
        assert len(materialized) > 0

        if scenario.requires_live_runtime:
            live_only += 1
            continue

        offline_checked += 1
        actual_decision, actual_findings = _evaluate_scenario_offline(
            coordinator, policy, scenario
        )
        expected_findings = [
            (f.sequence_number, f.rule_id, f.decision, f.is_critical)
            for f in scenario.expected_findings
        ]

        assert actual_decision == scenario.expected_final_decision, (
            f"Decision mismatch for {scenario.scenario_id}: "
            f"expected={scenario.expected_final_decision}, actual={actual_decision}"
        )
        assert sorted(actual_findings) == sorted(expected_findings), (
            f"Findings mismatch for {scenario.scenario_id}: "
            f"expected={expected_findings}, actual={actual_findings}"
        )

    assert offline_checked == 25  # 17 offline mandatory + 8 supplementary
    assert live_only == 3  # CANON-OP-IDEM, CANON-OP-GAP-001, CANON-OP-RETRY-DLQ


def test_full_regression_parameterized_variants_match_real_policy_engine() -> None:
    profile = get_profile("full_regression").model_copy(update={"supplementary_count": 60})
    _manifest, scenarios = build_dataset(profile, seed=7)

    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    policy = _active_policy()

    for scenario in scenarios:
        materialize_scenario_requests(scenario, run_id="reg-check")
        if scenario.requires_live_runtime:
            continue
        actual_decision, actual_findings = _evaluate_scenario_offline(
            coordinator, policy, scenario
        )
        expected_findings = [
            (f.sequence_number, f.rule_id, f.decision, f.is_critical)
            for f in scenario.expected_findings
        ]
        assert actual_decision == scenario.expected_final_decision, scenario.scenario_id
        assert sorted(actual_findings) == sorted(expected_findings), scenario.scenario_id
