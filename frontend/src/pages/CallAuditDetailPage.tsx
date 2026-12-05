import { useCallback, useEffect } from "react";
import { ArrowLeft, RefreshCw } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { Card } from "../components/ui/Card";
import {
  DecisionBadge,
  ProcessingStatusBadge,
  SeverityBadge,
} from "../components/ui/DomainBadges";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/ui/FeedbackStates";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type { CallAuditResponse } from "../types/api";
import { formatTimestamp } from "../utils/format";

export function CallAuditDetailPage() {
  const { externalCallId = "" } = useParams();
  const decodedId = decodeURIComponent(externalCallId);
  const { api } = useAppRuntime();

  const fetchAudit = useCallback(
    (signal: AbortSignal): Promise<CallAuditResponse> =>
      api.getCallAudit(decodedId, signal),
    [api, decodedId]
  );

  const query = useApiQuery(fetchAudit);

  useEffect(() => {
    query.refetch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [decodedId]);

  return (
    <PageContainer
      title={`Call Audit: ${decodedId}`}
      description="Single-snapshot audit trace from GET /api/v1/calls/{external_call_id}/audit showing ordered events, applied policy findings, and monotonic decisions."
      actions={
        <div style={{ display: "flex", gap: 8 }}>
          <Link to="/audit" className="vg-btn">
            <ArrowLeft size={14} aria-hidden="true" />
            Back to Explorer
          </Link>
          <button
            type="button"
            className="vg-btn vg-btn--primary"
            onClick={query.refetch}
            disabled={query.isLoading}
          >
            <RefreshCw size={14} aria-hidden="true" />
            Refresh
          </button>
        </div>
      }
    >
      {query.isLoading && !query.data && (
        <Card>
          <LoadingState label={`Loading audit trail for ${decodedId}…`} />
        </Card>
      )}

      {!query.isLoading && query.error && (
        <Card>
          <ErrorState
            title={
              query.error.status === 404
                ? "Call session not found"
                : `Failed to load call audit (${query.error.kind})`
            }
            message={query.error.message}
            onRetry={query.refetch}
          />
        </Card>
      )}

      {query.data && (
        <>
          <Card
            title="Session Summary & Monotonic Decision"
            headerAction={
              <DecisionBadge decision={query.data.highest_decision} />
            }
          >
            <dl className="vg-kv-list">
              <div className="vg-kv-item">
                <dt className="vg-kv-label">External Call ID</dt>
                <dd className="vg-kv-value vg-mono">
                  {query.data.external_call_id}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Session UUID</dt>
                <dd className="vg-kv-value vg-mono">
                  {query.data.call_session_id}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Agent ID</dt>
                <dd className="vg-kv-value vg-mono">{query.data.agent_id}</dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Call Status</dt>
                <dd className="vg-kv-value">
                  <StatusBadge
                    tone={query.data.status === "ENDED" ? "neutral" : "info"}
                  >
                    {query.data.status}
                  </StatusBadge>
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Events Recorded</dt>
                <dd className="vg-kv-value vg-mono">
                  {query.data.events.length}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Policy Findings</dt>
                <dd className="vg-kv-value vg-mono">
                  {query.data.findings.length}
                </dd>
              </div>
            </dl>
          </Card>

          <Card
            title="Ordered Event Timeline"
            subtitle="What happened → Which event was evaluated → What decision was produced"
          >
            {query.data.events.length === 0 ? (
              <EmptyState
                title="No events recorded"
                message="This call session exists in PostgreSQL/SQLite without any persisted events."
              />
            ) : (
              <div className="vg-timeline">
                {query.data.events.map((ev) => (
                  <article className="vg-timeline-item" key={ev.id}>
                    <div className="vg-timeline-head">
                      <div className="vg-timeline-meta">
                        <span className="vg-seq-pill">seq {ev.sequence_number}</span>
                        <strong className="vg-mono">{ev.event_type}</strong>
                        <StatusBadge tone="neutral">{ev.actor}</StatusBadge>
                        <ProcessingStatusBadge status={ev.processing_status} />
                      </div>
                      <DecisionBadge decision={ev.event_decision} />
                    </div>

                    <div className="vg-timeline-meta">
                      <span className="vg-inline-note vg-mono">
                        Occurred: {formatTimestamp(ev.occurred_at)}
                      </span>
                      <span className="vg-inline-note vg-mono">
                        Retries: {ev.retry_count}
                      </span>
                      {ev.failure_kind && (
                        <StatusBadge tone="danger">{ev.failure_kind}</StatusBadge>
                      )}
                    </div>

                    {ev.last_error && (
                      <p
                        className="vg-inline-note vg-mono"
                        style={{ color: "var(--vg-danger-text)" }}
                      >
                        Last error: {ev.last_error}
                      </p>
                    )}

                    {ev.dead_letter_reason && (
                      <p
                        className="vg-inline-note vg-mono"
                        style={{ color: "var(--vg-danger-text)" }}
                      >
                        Dead-letter ({formatTimestamp(ev.dead_lettered_at)}):{" "}
                        {ev.dead_letter_reason}
                      </p>
                    )}
                  </article>
                ))}
              </div>
            )}
          </Card>

          <Card
            title="Policy Findings Applied"
            subtitle="Traceable rule violations and review escalations persisted for this call"
          >
            {query.data.findings.length === 0 ? (
              <EmptyState
                title="No policy findings"
                message="All evaluated events in this call satisfied active safety rules without violations."
              />
            ) : (
              <div className="vg-timeline">
                {query.data.findings.map((finding) => (
                  <div
                    key={finding.id}
                    className={`vg-finding-box ${
                      finding.decision === "REVIEW" ? "vg-finding-box--warning" : ""
                    }`}
                  >
                    <div className="vg-timeline-head">
                      <div className="vg-timeline-meta">
                        <strong className="vg-mono">{finding.rule_id}</strong>
                        <DecisionBadge decision={finding.decision} />
                        <SeverityBadge severity={finding.severity} />
                        {finding.is_critical && (
                          <StatusBadge tone="danger">CRITICAL RULE</StatusBadge>
                        )}
                        {finding.policy_version && (
                          <StatusBadge tone="info">
                            policy {finding.policy_version}
                          </StatusBadge>
                        )}
                      </div>
                      <span className="vg-inline-note vg-mono">
                        {formatTimestamp(finding.created_at)}
                      </span>
                    </div>

                    <p style={{ margin: 0, fontSize: 13.5 }}>
                      {finding.explanation}
                    </p>

                    {Object.keys(finding.evidence).length > 0 && (
                      <details>
                        <summary
                          style={{
                            cursor: "pointer",
                            fontSize: 12,
                            color: "var(--vg-accent-text)",
                          }}
                        >
                          Inspect evidence payload
                        </summary>
                        <pre className="vg-json-pre vg-mono">
                          {JSON.stringify(finding.evidence, null, 2)}
                        </pre>
                      </details>
                    )}
                  </div>
                ))}
              </div>
            )}
          </Card>
        </>
      )}
    </PageContainer>
  );
}
