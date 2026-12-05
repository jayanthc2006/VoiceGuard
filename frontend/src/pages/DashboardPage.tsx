import { useCallback, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import type { ReadinessResult } from "../api/voiceguardApi";
import { Card } from "../components/ui/Card";
import { DistributionBarList } from "../components/ui/DistributionBarList";
import { DecisionBadge } from "../components/ui/DomainBadges";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/ui/FeedbackStates";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type {
  CallListResponse,
  ObservabilityMetricsResponse,
} from "../types/api";
import {
  formatCount,
  formatEvaluationThroughput,
  formatMs,
  formatPercent,
  formatTimestamp,
} from "../utils/format";

interface DashboardSnapshot {
  metrics: ObservabilityMetricsResponse;
  readiness: ReadinessResult;
  recentCalls: CallListResponse;
  decisionCounts: {
    ALLOW: number;
    REVIEW: number;
    DENY: number;
  };
  fetchedAt: string;
}

export function DashboardPage() {
  const { api } = useAppRuntime();
  const [lastRefreshed, setLastRefreshed] = useState<string | null>(null);

  const fetchDashboard = useCallback(
    async (signal: AbortSignal): Promise<DashboardSnapshot> => {
      const [metrics, readiness, recentCalls, allowRes, reviewRes, denyRes] =
        await Promise.all([
          api.getMetrics(signal),
          api.getReady(signal),
          api.listCalls({ page: 1, page_size: 5 }, signal),
          api.listCalls({ page: 1, page_size: 1, decision: "ALLOW" }, signal),
          api.listCalls({ page: 1, page_size: 1, decision: "REVIEW" }, signal),
          api.listCalls({ page: 1, page_size: 1, decision: "DENY" }, signal),
        ]);
      const fetchedAt = new Date().toISOString();
      setLastRefreshed(fetchedAt);
      return {
        metrics,
        readiness,
        recentCalls,
        decisionCounts: {
          ALLOW: allowRes.total,
          REVIEW: reviewRes.total,
          DENY: denyRes.total,
        },
        fetchedAt,
      };
    },
    [api]
  );

  const query = useApiQuery(fetchDashboard);

  return (
    <PageContainer
      title="Safety Overview"
      description="Live call-session safety decisions, event processing queue, and evaluation latency."
      actions={
        <div className="vg-action-group">
          {lastRefreshed && (
            <span className="vg-inline-note vg-mono">
              Refreshed: {formatTimestamp(lastRefreshed)}
            </span>
          )}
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
          <LoadingState
            label="Loading VoiceGuard operational metrics…"
            detail="Querying /api/v1/metrics, /ready, and /api/v1/calls"
          />
        </Card>
      )}

      {!query.isLoading && query.error && (
        <Card>
          <ErrorState
            title={`Failed to load dashboard metrics (${query.error.kind})`}
            message={query.error.message}
            onRetry={query.refetch}
          />
        </Card>
      )}

      {query.data && (() => {
        const throughputDisplay = formatEvaluationThroughput(
          query.data.metrics.throughput_events_per_sec,
          query.data.metrics.processing_events,
          query.data.metrics.active_workers
        );
        return (
        <>
          <div className="vg-kpi-grid" aria-label="Core operational metrics">
            <div className="vg-kpi-card vg-kpi-card--accent">
              <span className="vg-kpi-label">Total Calls</span>
              <span className="vg-kpi-value">
                {formatCount(query.data.recentCalls.total)}
              </span>
              <span className="vg-kpi-sub">Persisted call sessions</span>
            </div>
            <div className="vg-kpi-card vg-kpi-card--info">
              <span className="vg-kpi-label">Total Events</span>
              <span className="vg-kpi-value">
                {formatCount(query.data.metrics.total_events)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(query.data.metrics.evaluated_events)} evaluated
              </span>
            </div>
            <div
              className={`vg-kpi-card ${
                query.data.metrics.pending_queue_depth > 0
                  ? "vg-kpi-card--warning"
                  : "vg-kpi-card--success"
              }`}
            >
              <span className="vg-kpi-label vg-kpi-label--with-tip">
                <span>Pending Queue Depth</span>
                <InfoTooltip
                  label="About pending queue depth"
                  text="Some pending events may be waiting for earlier sequence numbers to be evaluated before they become eligible for processing."
                />
              </span>
              <span className="vg-kpi-value">
                {formatCount(query.data.metrics.pending_queue_depth)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(query.data.metrics.processing_events)} processing
              </span>
            </div>
            <div
              className={`vg-kpi-card ${
                query.data.metrics.failed_events > 0 ||
                query.data.metrics.dead_letter_events > 0
                  ? "vg-kpi-card--danger"
                  : "vg-kpi-card--success"
              }`}
            >
              <span className="vg-kpi-label">Failed / Dead-Letter</span>
              <span className="vg-kpi-value">
                {formatCount(query.data.metrics.failed_events)} /{" "}
                {formatCount(query.data.metrics.dead_letter_events)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(query.data.metrics.total_retries_attempted)} logical
                retries
              </span>
            </div>
            <div className="vg-kpi-card vg-kpi-card--accent">
              <span className="vg-kpi-label">Eval Throughput</span>
              <span
                className="vg-kpi-value"
                style={throughputDisplay.isIdle ? { fontSize: 17 } : undefined}
              >
                {throughputDisplay.primary}
              </span>
              <span className="vg-kpi-sub">{throughputDisplay.secondary}</span>
            </div>
          </div>

          <p className="vg-inline-note">
            Aggregates persisted call sessions, including synthetic
            demonstration and benchmark traffic where present.
          </p>

          <div className="vg-grid-2">
            <Card
              title="Call Session Decision Distribution"
              subtitle="Call sessions grouped by CallSession.highest_decision (not individual event counts)"
            >
              <DistributionBarList
                total={query.data.recentCalls.total}
                emptyLabel="No call sessions recorded yet."
                unitSingular="call"
                unitPlural="calls"
                segments={[
                  {
                    label: "ALLOW",
                    count: query.data.decisionCounts.ALLOW,
                    tone: "success",
                  },
                  {
                    label: "REVIEW",
                    count: query.data.decisionCounts.REVIEW,
                    tone: "warning",
                  },
                  {
                    label: "DENY",
                    count: query.data.decisionCounts.DENY,
                    tone: "danger",
                  },
                ]}
              />
            </Card>

            <Card
              title="Event Processing Lifecycle"
              subtitle="Individual events by processing status from GET /api/v1/metrics"
            >
              <DistributionBarList
                total={query.data.metrics.total_events}
                emptyLabel="No events ingested yet."
                unitSingular="event"
                unitPlural="events"
                fixedPercentDecimals={2}
                segments={[
                  {
                    label: "EVALUATED",
                    count: query.data.metrics.evaluated_events,
                    tone: "success",
                  },
                  {
                    label: "PENDING",
                    count: query.data.metrics.pending_queue_depth,
                    tone: "info",
                  },
                  {
                    label: "PROCESSING",
                    count: query.data.metrics.processing_events,
                    tone: "warning",
                  },
                  {
                    label: "FAILED",
                    count: query.data.metrics.failed_events,
                    tone: "danger",
                  },
                  {
                    label: "DEAD_LETTER",
                    count: query.data.metrics.dead_letter_events,
                    tone: "danger",
                  },
                ]}
              />
            </Card>
          </div>

          <div className="vg-grid-2">
            <Card
              title="Policy Evaluation Latency & Quality"
              subtitle="Point-in-time backend metrics from available in-process evaluation observations (not historical time-series or SLA benchmarks)"
            >
              <dl className="vg-kv-list">
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Latency P50</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatMs(query.data.metrics.latency_ms_p50)}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Latency P95</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatMs(query.data.metrics.latency_ms_p95)}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Latency P99</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatMs(query.data.metrics.latency_ms_p99)}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Labeled Samples</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatCount(query.data.metrics.labeled_samples)}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Accuracy / Precision / Recall</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatPercent(query.data.metrics.accuracy)} /{" "}
                    {formatPercent(query.data.metrics.precision)} /{" "}
                    {formatPercent(query.data.metrics.recall)}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Retries Scheduled</dt>
                  <dd className="vg-kv-value vg-mono">
                    {formatCount(query.data.metrics.retry_scheduled_events)}
                  </dd>
                </div>
              </dl>
              <p className="vg-inline-note" style={{ marginTop: 12 }}>
                Percentiles reflect current available backend observations and may
                be identical when the active observation set is small.
              </p>
            </Card>

            <Card
              title="API Readiness & Active Policy"
              subtitle="Live status from GET /ready"
              headerAction={
                <StatusBadge
                  tone={query.data.readiness.isReady ? "success" : "warning"}
                  showDot
                >
                  {query.data.readiness.payload.status.toUpperCase()}
                </StatusBadge>
              }
            >
              <dl className="vg-kv-list">
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Database Ready</dt>
                  <dd className="vg-kv-value">
                    <StatusBadge
                      tone={
                        query.data.readiness.payload.database_ready
                          ? "success"
                          : "danger"
                      }
                    >
                      {query.data.readiness.payload.database_ready
                        ? "Connected"
                        : "Unavailable"}
                    </StatusBadge>
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Active Critical Policy</dt>
                  <dd className="vg-kv-value vg-mono">
                    {query.data.readiness.payload.critical_policy_ready
                      ? query.data.readiness.payload.active_policy_version ??
                        "active"
                      : "UNAVAILABLE"}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Audit Mode</dt>
                  <dd className="vg-kv-value vg-mono">
                    {query.data.readiness.payload.audit_mode}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Time-Series Telemetry</dt>
                  <dd className="vg-kv-value">
                    Point-in-time only (no history API)
                  </dd>
                </div>
              </dl>
            </Card>
          </div>

          <Card
            title="Recent Call Sessions"
            subtitle="Most recently updated sessions — select any call to open its full audit trail"
            headerAction={
              <Link to="/audit" className="vg-btn">
                Open Call Explorer
              </Link>
            }
          >
            {query.data.recentCalls.items.length === 0 ? (
              <EmptyState
                title="No call sessions recorded"
                message="Ingest voice events via POST /api/v1/events to populate call sessions and audit trails."
              />
            ) : (
              <div className="vg-table-wrap">
                <table className="vg-table">
                  <thead>
                    <tr>
                      <th>External Call ID</th>
                      <th>Agent</th>
                      <th>Status</th>
                      <th>Highest Decision</th>
                      <th>Events</th>
                      <th>Findings</th>
                      <th>Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {query.data.recentCalls.items.map((call) => (
                      <tr key={call.call_session_id}>
                        <td className="vg-mono">
                          <Link
                            to={`/audit/${encodeURIComponent(call.external_call_id)}`}
                            className="vg-id-truncate"
                            title={call.external_call_id}
                            style={{ color: "var(--vg-accent-text)", fontWeight: 600 }}
                          >
                            {call.external_call_id}
                          </Link>
                        </td>
                        <td className="vg-mono">{call.agent_id}</td>
                        <td>
                          <StatusBadge
                            tone={call.status === "ENDED" ? "neutral" : "info"}
                          >
                            {call.status}
                          </StatusBadge>
                        </td>
                        <td>
                          <DecisionBadge decision={call.highest_decision} />
                        </td>
                        <td className="vg-mono">{call.event_count}</td>
                        <td className="vg-mono">{call.finding_count}</td>
                        <td className="vg-mono">
                          {formatTimestamp(call.updated_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
        );
      })()}
    </PageContainer>
  );
}
