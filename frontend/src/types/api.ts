/**
 * TypeScript API contracts matching VoiceGuard FastAPI backend schemas:
 * - src/voiceguard/domain.py
 * - src/voiceguard/schemas/{health,metrics,events,policies}.py
 */

export type Decision = "ALLOW" | "REVIEW" | "DENY";

export type EventType =
  | "user_utterance"
  | "agent_utterance"
  | "tool_call"
  | "tool_result"
  | "system_event"
  | "call_ended";

export type Actor = "user" | "agent" | "tool" | "system";

export type ProcessingStatus =
  | "PENDING"
  | "PROCESSING"
  | "EVALUATED"
  | "FAILED"
  | "DEAD_LETTER";

export type FailureKind = "TRANSIENT" | "PERMANENT";

export type Severity = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type AuditMode = "sync" | "async";

export type CallStatus = "ACTIVE" | "ENDED";

/** GET /health */
export interface HealthResponse {
  status: string;
  service: string;
  version: string;
}

/** GET /ready (returns HTTP 200 when ready, or HTTP 503 when degraded/not_ready) */
export interface ReadinessResponse {
  status: string;
  database_ready: boolean;
  critical_policy_ready: boolean;
  active_policy_version: string | null;
  audit_mode: AuditMode | string;
  worker_ready: boolean | null;
  active_workers: number;
}

/** GET /api/v1/metrics */
export interface ObservabilityMetricsResponse {
  total_events: number;
  evaluated_events: number;
  failed_events: number;
  pending_queue_depth: number;
  processing_events: number;
  retry_scheduled_events: number;
  dead_letter_events: number;
  total_retries_attempted: number;
  active_workers: number;
  throughput_events_per_sec: number;
  latency_ms_p50: number;
  latency_ms_p95: number;
  latency_ms_p99: number;
  labeled_samples: number;
  accuracy: number | null;
  precision: number | null;
  recall: number | null;
}

export type WorkerHealthStatus =
  | "HEALTHY"
  | "STALE"
  | "STARTING"
  | "STOPPING"
  | "STOPPED";

/** GET /api/v1/workers item */
export interface WorkerHeartbeatItem {
  worker_id: string;
  status: string;
  health_status: WorkerHealthStatus;
  is_stale: boolean;
  heartbeat_age_seconds: number;
  started_at: string;
  last_heartbeat_at: string;
  processed_count: number;
  failed_count: number;
  last_error: string | null;
}

/** GET /api/v1/workers response */
export interface WorkerListResponse {
  workers: WorkerHeartbeatItem[];
  total_workers: number;
  active_workers: number;
  stale_workers: number;
  stopped_workers: number;
  stale_threshold_seconds: number;
  audit_mode: AuditMode | string;
  observed_at: string;
}

/** Shared finding structure returned by ingestion and call audit endpoints */
export interface FindingOut {
  id: string;
  rule_id: string;
  decision: Decision;
  severity: Severity;
  explanation: string;
  evidence: Record<string, unknown>;
  is_critical: boolean;
  policy_version: string | null;
  created_at: string;
}

/** POST /api/v1/events request */
export interface EventIngestRequest {
  external_call_id: string;
  agent_id: string;
  idempotency_key: string;
  sequence_number: number;
  event_type: EventType;
  actor: Actor;
  occurred_at: string;
  payload: Record<string, unknown>;
}

/** POST /api/v1/events response (201 Created or 200 OK idempotent replay) */
export interface EventIngestResponse {
  event_id: string;
  call_session_id: string;
  external_call_id: string;
  sequence_number: number;
  processing_status: ProcessingStatus;
  event_decision: Decision | null;
  call_decision: Decision;
  idempotent_replay: boolean;
  findings: FindingOut[];
}

export interface CallEventSummary {
  id: string;
  sequence_number: number;
  event_type: EventType;
  actor: Actor;
  occurred_at: string;
  processing_status: ProcessingStatus;
  event_decision: Decision | null;
  retry_count: number;
  last_error: string | null;
  failure_kind: FailureKind | string | null;
  next_retry_at: string | null;
  dead_lettered_at: string | null;
  dead_letter_reason: string | null;
}

/** GET /api/v1/calls/{external_call_id}/audit */
export interface CallAuditResponse {
  call_session_id: string;
  external_call_id: string;
  agent_id: string;
  highest_decision: Decision;
  status: string;
  events: CallEventSummary[];
  findings: FindingOut[];
}

/** GET /api/v1/calls query parameters */
export interface CallListParams {
  page?: number;
  page_size?: number;
  search?: string;
  status?: CallStatus;
  decision?: Decision;
}

/** GET /api/v1/calls item */
export interface CallSessionListItem {
  call_session_id: string;
  external_call_id: string;
  agent_id: string;
  status: string;
  highest_decision: Decision;
  event_count: number;
  finding_count: number;
  started_at: string;
  ended_at: string | null;
  created_at: string;
  updated_at: string;
  latest_event_at: string | null;
}

/** GET /api/v1/calls paginated response */
export interface CallListResponse {
  items: CallSessionListItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

/** POST /api/v1/calls/{external_call_id}/reconcile */
export interface ReconcileResponse {
  status: string;
  external_call_id: string;
  missing_sequence: number | null;
  earliest_blocked_event_id: string | null;
  first_blocked_created_at: string | null;
  idle_seconds: number | null;
  gap_timeout_seconds: number;
  call_decision: Decision;
  event_left_pending: boolean;
  events_evaluated: number;
  authorization: string;
}

/** POST /api/v1/events/retry-failed */
export interface RetryFailedEventsResponse {
  recovered_events: number;
}

export interface PolicyFindingOut {
  rule_id: string;
  decision: Decision;
  severity: Severity;
  explanation: string;
  evidence: Record<string, unknown>;
  is_critical: boolean;
}

/** POST /api/v1/policies/evaluate request */
export interface PolicyEvaluateRequest {
  external_call_id?: string;
  sequence_number?: number;
  event_type: EventType;
  actor: Actor;
  payload?: Record<string, unknown>;
  history?: Array<Record<string, unknown>>;
  policy_version?: string | null;
}

/** POST /api/v1/policies/evaluate response */
export interface PolicyEvaluateResponse {
  decision: Decision;
  policy_name: string;
  policy_version: string | null;
  fail_closed_triggered: boolean;
  findings: PolicyFindingOut[];
}

/** GET /api/v1/policies/versions item */
export interface PolicyVersionOut {
  id: string;
  policy_name: string;
  version: string;
  is_active: boolean;
  is_critical: boolean;
  config_sha256: string;
  config_json: Record<string, unknown>;
}
