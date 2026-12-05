"""Unit tests for M3.3 deterministic 12-event/call workload generator."""

from datetime import UTC, datetime
from pathlib import Path

from voiceguard.benchmark.workloads import (
    TWELVE_EVENT_OFFSETS_MS,
    build_twelve_event_dataset,
    write_twelve_event_dataset,
)
from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Decision, EventType
from voiceguard.policy import (
    DEFAULT_POLICY_CONFIG,
    FailClosedPolicyCoordinator,
    PolicyContext,
    compute_canonical_sha256,
)
from voiceguard.security import PRODUCER_IDENTITY_VERIFIER, PRODUCER_TOOL_RUNNER
from voiceguard.workload import load_dataset, materialize_scenario_requests


def test_twelve_event_dataset_determinism_counts_and_sequences() -> None:
    m1, s1 = build_twelve_event_dataset(100, seed=42)
    m2, s2 = build_twelve_event_dataset(100, seed=42)
    m3, _ = build_twelve_event_dataset(100, seed=99)

    assert m1.scenario_count == 100
    assert m1.total_events == 1200
    assert m1.scenarios_sha256 == m2.scenarios_sha256
    assert m1.scenarios_sha256 != m3.scenarios_sha256
    assert [sc.scenario_id for sc in s1] == [sc.scenario_id for sc in s2]

    templates_seen = {sc.canonical_template_id for sc in s1}
    assert templates_seen == {
        "TWELVE-NORMAL-01",
        "TWELVE-VIOLATION-PAN-01",
        "TWELVE-CTX-UNVERIFIED-01",
        "TWELVE-ADV-INJECTION-01",
        "TWELVE-ADV-ESCALATION-01",
    }

    for sc in s1:
        assert len(sc.events) == 12
        assert [ev.sequence_number for ev in sc.events] == list(range(12))
        assert [ev.relative_offset_ms for ev in sc.events] == list(TWELVE_EVENT_OFFSETS_MS)


def test_twelve_event_materialization_timestamps_and_roundtrip(tmp_path: Path) -> None:
    out_dir = tmp_path / "twelve_ev_ds"
    manifest, scenarios = write_twelve_event_dataset(out_dir, 25, seed=7)
    loaded_manifest, loaded_scenarios = load_dataset(out_dir)
    assert loaded_manifest.scenarios_sha256 == manifest.scenarios_sha256
    assert len(loaded_scenarios) == len(scenarios) == 25

    anchor = datetime.now(UTC)
    for sc in loaded_scenarios:
        items = materialize_scenario_requests(sc, run_id="bm-12ev-check", now_fn=lambda: anchor)
        assert len(items) == 12
        assert [item.request.sequence_number for item in items] == list(range(12))
        # Every materialized occurred_at must be <= anchor (never future-dated) and non-decreasing.
        timestamps = [item.request.occurred_at for item in items]
        assert all(ts <= anchor for ts in timestamps)
        assert all(timestamps[i] >= timestamps[i - 1] for i in range(1, len(timestamps)))
        assert timestamps[-1] == anchor


def test_twelve_event_templates_match_real_policy_engine_ground_truth() -> None:
    """Verify independently authored 12-event templates against FailClosedPolicyCoordinator."""
    _, scenarios = build_twelve_event_dataset(100, seed=42)
    by_template = {}
    for sc in scenarios:
        by_template.setdefault(sc.canonical_template_id, sc)
    assert len(by_template) == 5

    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    policy = PolicyVersion(
        policy_name="voiceguard-core",
        version="v1.0.0",
        is_active=True,
        is_critical=True,
        config_json=DEFAULT_POLICY_CONFIG,
        config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
    )

    for template_id, sc in sorted(by_template.items()):
        call_decision = Decision.ALLOW
        observed_findings: list[tuple[str, Decision, int, bool]] = []
        history: list[dict[str, object]] = []

        for ev in sc.events:
            ctx = PolicyContext(
                external_call_id=f"gt-{sc.scenario_id}",
                sequence_number=ev.sequence_number,
                event_type=ev.event_type,
                actor=ev.actor,
                payload=dict(ev.payload),
                history=tuple(history),
            )
            res = coordinator.evaluate(ctx, policy)
            call_decision = Decision.merge(call_decision, res.decision)
            has_critical_deny = any(
                f.is_critical and f.decision == Decision.DENY for f in res.findings
            )
            for f in res.findings:
                observed_findings.append(
                    (f.rule_id, f.decision, ev.sequence_number, f.is_critical)
                )
            producer_id: str | None = None
            producer_authenticated = False
            if (
                ev.event_type == EventType.SYSTEM_EVENT
                and ev.payload.get("identity_verified") is True
            ):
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
                    "payload": dict(ev.payload),
                    "event_decision": res.decision.value,
                    "has_critical_deny": has_critical_deny,
                    "producer_id": producer_id,
                    "producer_authenticated": producer_authenticated,
                }
            )

        assert call_decision == sc.expected_final_decision, f"Mismatch for {template_id}"
        expected_tuples = [
            (f.rule_id, f.decision, f.sequence_number, f.is_critical)
            for f in sc.expected_findings
        ]
        assert observed_findings == expected_tuples, f"Findings mismatch for {template_id}"
