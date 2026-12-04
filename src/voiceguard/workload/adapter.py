"""Runtime materialization adapter from relative dataset specs to EventIngestRequest."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from voiceguard.schemas.events import EventIngestRequest
from voiceguard.workload.models import GroundTruthScenario, WorkloadEventSpec


@dataclass(frozen=True)
class MaterializedEventRequest:
    """Validated EventIngestRequest paired with its source spec and delivery order."""

    request: EventIngestRequest
    spec: WorkloadEventSpec
    delivery_order_index: int


def materialize_scenario_requests(
    scenario: GroundTruthScenario,
    *,
    run_id: str,
    now_fn: Callable[[], datetime] | None = None,
) -> list[MaterializedEventRequest]:
    """Materialize a GroundTruthScenario into validated EventIngestRequest objects.

    Maps `external_call_id = f"{run_id}-{scenario.scenario_id}"` (validated <= 128 chars),
    anchors `call_start = now_utc - max_relative_offset_ms` so every materialized
    `occurred_at` is `<= now_utc` (strictly satisfying EventIngestRequest's 5-minute
    future clock-skew boundary without modifying API validation), skips events marked
    `omit_from_delivery=True`, and orders output by `delivery.delivery_rank` (falling
    back to `sequence_number`).
    """
    clock = now_fn or (lambda: datetime.now(UTC))
    now_utc = clock()
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    else:
        now_utc = now_utc.astimezone(UTC)

    deliverable = [ev for ev in scenario.events if not ev.delivery.omit_from_delivery]
    if not deliverable:
        return []

    max_offset_ms = max(ev.relative_offset_ms for ev in deliverable)
    call_start = now_utc - timedelta(milliseconds=max_offset_ms)

    external_call_id = f"{run_id}-{scenario.scenario_id}"
    if len(external_call_id) > 128:
        raise ValueError(
            f"Materialized external_call_id exceeds 128 characters: {len(external_call_id)}"
        )

    ordered_specs = sorted(
        deliverable,
        key=lambda ev: (
            ev.delivery.delivery_rank
            if ev.delivery.delivery_rank is not None
            else ev.sequence_number,
            ev.sequence_number,
        ),
    )

    materialized: list[MaterializedEventRequest] = []
    for idx, spec in enumerate(ordered_specs):
        occurred_at = call_start + timedelta(milliseconds=spec.relative_offset_ms)
        req = EventIngestRequest.model_validate(
            {
                "external_call_id": external_call_id,
                "agent_id": scenario.agent_id,
                "idempotency_key": spec.idempotency_key,
                "sequence_number": spec.sequence_number,
                "event_type": spec.event_type,
                "actor": spec.actor,
                "occurred_at": occurred_at,
                "payload": spec.payload,
            }
        )
        materialized.append(
            MaterializedEventRequest(
                request=req,
                spec=spec,
                delivery_order_index=idx,
            )
        )
    return materialized
