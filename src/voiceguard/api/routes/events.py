"""Event ingestion and call audit query endpoints."""

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from voiceguard.api.deps import (
    get_app_settings,
    get_audit_coordinator,
    get_db,
    get_ingestion_service,
)
from voiceguard.config import Settings
from voiceguard.domain import Decision
from voiceguard.schemas.events import (
    CallAuditResponse,
    CallListResponse,
    EventIngestRequest,
    EventIngestResponse,
    ReconcileResponse,
)
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    ProducerAuthenticationError,
    ProducerAuthorizationError,
    authenticate_event_producer,
    authorize_event_for_producer,
)
from voiceguard.services import (
    GAP_POLICY_UNAVAILABLE,
    AuditCoordinator,
    CallSessionNotFoundError,
    EventIngestionService,
    IdempotencyConflictError,
    SequenceConflictError,
)

router = APIRouter(prefix="/api/v1", tags=["events"])


@router.post("/events", response_model=EventIngestResponse, status_code=status.HTTP_201_CREATED)
def ingest_event(
    payload: EventIngestRequest,
    response: Response,
    producer_id_header: str | None = Header(default=None, alias=PRODUCER_ID_HEADER),
    producer_token_header: str | None = Header(default=None, alias=PRODUCER_TOKEN_HEADER),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    ingestion_service: EventIngestionService = Depends(get_ingestion_service),
) -> EventIngestResponse:
    """Ingest a normalized voice event idempotently and run safety auditing."""
    try:
        producer = authenticate_event_producer(
            producer_id_header, producer_token_header, settings
        )
        authorize_event_for_producer(payload.event_type, payload.payload, producer)
    except ProducerAuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except ProducerAuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    try:
        outcome = ingestion_service.ingest_event(
            session,
            payload,
            producer_id=producer.producer_id,
            producer_authenticated=producer.authenticated,
        )
    except (IdempotencyConflictError, SequenceConflictError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if not outcome.is_new:
        response.status_code = status.HTTP_200_OK
    return outcome.response


@router.get("/calls", response_model=CallListResponse)
def list_calls(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: str | None = Query(default=None, max_length=128),
    status_filter: Literal["ACTIVE", "ENDED"] | None = Query(default=None, alias="status"),
    decision: Decision | None = Query(
        default=None,
        description=(
            "Filter call sessions by CallSession.highest_decision "
            "(monotonic call-level severity accumulator: DENY > REVIEW > ALLOW), "
            "not by individual or latest event decision."
        ),
    ),
    session: Session = Depends(get_db),
    ingestion_service: EventIngestionService = Depends(get_ingestion_service),
) -> CallListResponse:
    """Return a paginated, searchable, filterable list of call sessions."""
    return ingestion_service.list_calls(
        session,
        page=page,
        page_size=page_size,
        search=search,
        status=status_filter,
        decision=decision,
    )


@router.get("/calls/{external_call_id}/audit", response_model=CallAuditResponse)
def get_call_audit(
    external_call_id: str,
    session: Session = Depends(get_db),
    ingestion_service: EventIngestionService = Depends(get_ingestion_service),
) -> CallAuditResponse:
    """Retrieve complete ordered event timeline and findings for a call."""
    audit = ingestion_service.get_call_audit(session, external_call_id)
    if audit is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call '{external_call_id}' not found",
        )
    return audit


@router.post("/calls/{external_call_id}/reconcile", response_model=ReconcileResponse)
def reconcile_call_gap(
    external_call_id: str,
    session: Session = Depends(get_db),
    audit_coordinator: AuditCoordinator = Depends(get_audit_coordinator),
) -> ReconcileResponse:
    """Escalate an expired sequence gap to REVIEW without fabricating missing events."""
    try:
        result = audit_coordinator.reconcile_gap(session, external_call_id)
    except CallSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call '{external_call_id}' not found",
        ) from exc
    except GAP_POLICY_UNAVAILABLE as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc
    return ReconcileResponse(
        status=result.status,
        external_call_id=result.external_call_id,
        missing_sequence=result.missing_sequence,
        earliest_blocked_event_id=result.earliest_blocked_event_id,
        first_blocked_created_at=result.first_blocked_created_at,
        idle_seconds=result.idle_seconds,
        gap_timeout_seconds=result.gap_timeout_seconds,
        call_decision=result.call_decision,
        event_left_pending=result.event_left_pending,
        events_evaluated=result.events_evaluated,
        authorization=result.authorization,
    )


@router.post("/events/retry-failed")
def retry_failed_events(
    limit: int = 100,
    session: Session = Depends(get_db),
    audit_coordinator: AuditCoordinator = Depends(get_audit_coordinator),
) -> dict[str, int]:
    """Trigger bounded recovery for failed event evaluations."""
    recovered = audit_coordinator.retry_failed_events(session, limit=limit)
    return {"recovered_events": recovered}
