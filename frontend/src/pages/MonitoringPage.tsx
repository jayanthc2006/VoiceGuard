import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Check, Copy, RefreshCw } from "lucide-react";
import type { ReadinessResult } from "../api/voiceguardApi";
import { Card } from "../components/ui/Card";
import { DistributionBarList } from "../components/ui/DistributionBarList";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/ui/FeedbackStates";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge, type BadgeTone } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type {
  HealthResponse,
  ObservabilityMetricsResponse,
  WorkerHealthStatus,
  WorkerHeartbeatItem,
  WorkerListResponse,
} from "../types/api";
import {
  formatCount,
  formatEvaluationThroughput,
  formatMs,
  formatTimestamp,
} from "../utils/format";

const AUTO_REFRESH_INTERVAL_MS = 15_000;

type WorkerFilter = "current" | "active" | "stale" | "stopped";

interface MonitoringSnapshot {
  health: HealthResponse;
  readiness: ReadinessResult;
  metrics: ObservabilityMetricsResponse;
  workers: WorkerListResponse;
  fetchedAt: string;
}

function workerHealthTone(status: WorkerHealthStatus): BadgeTone {
  switch (status) {
    case "HEALTHY":
      return "success";
    case "STALE":
      return "danger";
    case "STARTING":
    case "STOPPING":
      return "warning";
    case "STOPPED":
    default:
      return "neutral";
  }
}

function formatAgeSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) {
    return "—";
  }
  if (seconds < 60) {
    return `${seconds.toFixed(1)}s`;
  }
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  return `${mins}m ${rem}s`;
}

function buildDegradationMessage(data: MonitoringSnapshot): string {
  if (!data.readiness.payload.database_ready) {
    return "Database readiness check failed — API is not ready.";
  }
  if (
    data.readiness.payload.audit_mode === "async" &&
    data.workers.active_workers === 0
  ) {
    return "Async audit mode is active with zero healthy workers; queued events will not drain until a worker registers a fresh heartbeat.";
  }
  if (data.workers.stale_workers > 0 && data.workers.active_workers > 0) {
    const staleCount = data.workers.stale_workers;
    const activeCount = data.workers.active_workers;
    const stalePhrase =
      staleCount === 1
        ? "worker record has a stale heartbeat"
        : "worker records have stale heartbeats";
    const activeVerb = activeCount === 1 ? "worker is" : "workers are";
    return `${staleCount} ${stalePhrase}. The ${activeCount} currently active ${activeVerb} healthy.`;
  }
  if (data.workers.stale_workers > 0) {
    const staleCount = data.workers.stale_workers;
    return `${staleCount} stale worker heartbeat${staleCount === 1 ? "" : "s"} exceeded the ${data.workers.stale_threshold_seconds}s staleness threshold.`;
  }
  return `API readiness reported ${data.readiness.payload.status.toUpperCase()} (HTTP ${data.readiness.httpStatus}).`;
}

interface WorkerTableProps {
  rows: readonly WorkerHeartbeatItem[];
  copiedWorkerId: string | null;
  onCopyWorkerId: (workerId: string) => void;
}

function WorkerHeartbeatTable({
  rows,
  copiedWorkerId,
  onCopyWorkerId,
}: WorkerTableProps) {
  return (
    <div className="vg-table-wrap">
      <table className="vg-table">
        <thead>
          <tr>
            <th>Worker ID</th>
            <th>Health</th>
            <th>Raw Status</th>
            <th>Heartbeat Age</th>
            <th>Processed</th>
            <th>Failed</th>
            <th>Last Heartbeat</th>
            <th>Last Error</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((w) => {
            const isCopied = copiedWorkerId === w.worker_id;
            return (
              <tr key={w.worker_id}>
                <td>
                  <div className="vg-id-cell">
                    <span
                      className="vg-mono vg-id-truncate"
                      style={{ fontWeight: 600 }}
                      title={w.worker_id}
                    >
                      {w.worker_id}
                    </span>
                    <button
                      type="button"
                      className="vg-copy-btn"
                      onClick={() => onCopyWorkerId(w.worker_id)}
                      aria-label={`Copy worker ID ${w.worker_id}`}
                    >
                      {isCopied ? (
                        <Check size={11} aria-hidden="true" />
                      ) : (
                        <Copy size={11} aria-hidden="true" />
                      )}
                    </button>
                  </div>
                </td>
                <td>
                  <StatusBadge
                    tone={workerHealthTone(w.health_status)}
                    showDot
                  >
                    {w.health_status}
                  </StatusBadge>
                </td>
                <td className="vg-mono">{w.status}</td>
                <td className="vg-mono">
                  {formatAgeSeconds(w.heartbeat_age_seconds)}
                </td>
                <td className="vg-mono">{formatCount(w.processed_count)}</td>
                <td className="vg-mono">{formatCount(w.failed_count)}</td>
                <td className="vg-mono">
                  {formatTimestamp(w.last_heartbeat_at)}
                </td>
                <td>
                  {w.last_error ? (
                    <span className="vg-error-snippet" title={w.last_error}>
                      {w.last_error}
                    </span>
                  ) : (
                    <span className="vg-inline-note">None</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function MonitoringPage() {
  const { api } = useAppRuntime();
  const [autoRefresh, setAutoRefresh] = useState(false);
  const [lastRefreshed, setLastRefreshed] = useState<string | null>(null);
  const [workerFilter, setWorkerFilter] = useState<WorkerFilter>("current");
  const [copiedWorkerId, setCopiedWorkerId] = useState<string | null>(null);

  const fetchMonitoring = useCallback(
    async (signal: AbortSignal): Promise<MonitoringSnapshot> => {
      const [health, readiness, metrics, workers] = await Promise.all([
        api.getHealth(signal),
        api.getReady(signal),
        api.getMetrics(signal),
        api.listWorkers(signal),
      ]);
      const fetchedAt = new Date().toISOString();
      setLastRefreshed(fetchedAt);
      return { health, readiness, metrics, workers, fetchedAt };
    },
    [api]
  );

  const query = useApiQuery(fetchMonitoring);
  const { refetch } = query;

  useEffect(() => {
    if (!autoRefresh) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      refetch();
    }, AUTO_REFRESH_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refetch]);

  const handleCopyWorkerId = async (workerId: string) => {
    try {
      await navigator.clipboard.writeText(workerId);
      setCopiedWorkerId(workerId);
      window.setTimeout(() => {
        setCopiedWorkerId((prev) => (prev === workerId ? null : prev));
      }, 1800);
    } catch {
      // Clipboard API may be unavailable in restricted contexts; ignore silently.
    }
  };

  const data = query.data;
  const hasWorkerDegradation = Boolean(
    data &&
      (data.workers.stale_workers > 0 ||
        (data.readiness.payload.audit_mode === "async" &&
          data.workers.active_workers === 0) ||
        !data.readiness.isReady)
  );

  const activeRows =
    data?.workers.workers.filter(
      (w) =>
        w.health_status === "HEALTHY" ||
        w.health_status === "STARTING" ||
        w.health_status === "STOPPING"
    ) ?? [];
  const staleRows =
    data?.workers.workers.filter((w) => w.health_status === "STALE") ?? [];
  const stoppedRows =
    data?.workers.workers.filter((w) => w.health_status === "STOPPED") ?? [];
  const currentRows = [...activeRows, ...staleRows];

  const primaryRows =
    workerFilter === "active"
      ? activeRows
      : workerFilter === "stale"
        ? staleRows
        : workerFilter === "stopped"
          ? stoppedRows
          : currentRows;

  return (
    <PageContainer
      title="Workers & Queue"
      description="Live worker heartbeats, staleness detection, queue depth, and evaluation throughput."
      actions={
        <div className="vg-action-group">
          {lastRefreshed && (
            <span className="vg-inline-note vg-mono">
              Refreshed: {formatTimestamp(lastRefreshed)}
            </span>
          )}
          <label className="vg-toggle-label">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
            />
            <span>Auto-refresh (15s)</span>
          </label>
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
      {query.isLoading && !data && (
        <Card>
          <LoadingState
            label="Loading operational monitoring telemetry…"
            detail="Querying service readiness, queue metrics, and worker heartbeats"
          />
        </Card>
      )}

      {!query.isLoading && query.error && !data && (
        <Card>
          <ErrorState
            title={`Failed to load monitoring data (${query.error.kind})`}
            message={query.error.message}
            onRetry={query.refetch}
          />
        </Card>
      )}

      {data && query.error && (
        <div className="vg-alert-banner vg-alert-banner--danger" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>
            Last refresh failed ({query.error.kind}): {query.error.message}.
            Showing last captured snapshot.
          </span>
        </div>
      )}

      {data && (() => {
        const throughputDisplay = formatEvaluationThroughput(
          data.metrics.throughput_events_per_sec,
          data.metrics.processing_events,
          data.metrics.active_workers
        );
        return (
        <>
          {hasWorkerDegradation && (
            <div
              className="vg-alert-banner vg-alert-banner--warning"
              role="alert"
            >
              <AlertTriangle size={16} aria-hidden="true" />
              <span>{buildDegradationMessage(data)}</span>
            </div>
          )}

          <div className="vg-kpi-grid" aria-label="Operational monitoring KPIs">
            <div
              className={`vg-kpi-card ${
                data.readiness.isReady
                  ? "vg-kpi-card--success"
                  : "vg-kpi-card--warning"
              }`}
            >
              <span className="vg-kpi-label">API Readiness</span>
              <span className="vg-kpi-value" style={{ fontSize: 19 }}>
                {data.readiness.isReady
                  ? "READY"
                  : data.readiness.payload.status.toUpperCase()}
              </span>
              <span className="vg-kpi-sub">
                /health: {data.health.status} · /ready: HTTP{" "}
                {data.readiness.httpStatus}
              </span>
            </div>
            <div
              className={`vg-kpi-card ${
                data.workers.active_workers > 0
                  ? "vg-kpi-card--success"
                  : "vg-kpi-card--warning"
              }`}
            >
              <span className="vg-kpi-label">Active Workers</span>
              <span className="vg-kpi-value">
                {formatCount(data.workers.active_workers)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(data.workers.stale_workers)} stale ·{" "}
                {formatCount(data.workers.stopped_workers)} stopped
              </span>
            </div>
            <div
              className={`vg-kpi-card ${
                data.metrics.pending_queue_depth > 0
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
                {formatCount(data.metrics.pending_queue_depth)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(data.metrics.processing_events)} processing
              </span>
            </div>
            <div
              className={`vg-kpi-card ${
                data.metrics.failed_events > 0 ||
                data.metrics.dead_letter_events > 0
                  ? "vg-kpi-card--danger"
                  : "vg-kpi-card--success"
              }`}
            >
              <span className="vg-kpi-label">Failed / Dead-Letter</span>
              <span className="vg-kpi-value">
                {formatCount(data.metrics.failed_events)} /{" "}
                {formatCount(data.metrics.dead_letter_events)}
              </span>
              <span className="vg-kpi-sub">
                {formatCount(data.metrics.retry_scheduled_events)} retry
                scheduled · {formatCount(data.metrics.total_retries_attempted)}{" "}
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
              <span
                className="vg-kpi-sub"
                title="Point-in-time latency percentiles from available in-process backend observations (not historical time-series or SLA benchmarks)"
              >
                {data.metrics.throughput_events_per_sec === 0 &&
                data.metrics.processing_events > 0
                  ? `${formatCount(data.metrics.processing_events)} processing · `
                  : ""}
                P50 {formatMs(data.metrics.latency_ms_p50)} · P95{" "}
                {formatMs(data.metrics.latency_ms_p95)} · P99{" "}
                {formatMs(data.metrics.latency_ms_p99)}
              </span>
            </div>
          </div>

          <div className="vg-grid-2">
            <Card
              title="Service & Database Readiness"
              subtitle="Live probes from liveness and readiness checks"
              headerAction={
                <StatusBadge
                  tone={
                    data.readiness.isReady
                      ? "success"
                      : data.readiness.payload.database_ready
                        ? "warning"
                        : "danger"
                  }
                  showDot
                >
                  {data.readiness.payload.status.toUpperCase()}
                </StatusBadge>
              }
            >
              <dl className="vg-kv-list">
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">API Service</dt>
                  <dd className="vg-kv-value vg-mono">
                    {data.health.service} v{data.health.version}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Database Readiness</dt>
                  <dd className="vg-kv-value">
                    <StatusBadge
                      tone={
                        data.readiness.payload.database_ready
                          ? "success"
                          : "danger"
                      }
                    >
                      {data.readiness.payload.database_ready
                        ? "Connected"
                        : "Unavailable"}
                    </StatusBadge>
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Critical Policy</dt>
                  <dd className="vg-kv-value vg-mono">
                    {data.readiness.payload.critical_policy_ready
                      ? data.readiness.payload.active_policy_version ?? "active"
                      : "UNAVAILABLE (fail-closed)"}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Audit Mode / Stale Threshold</dt>
                  <dd className="vg-kv-value vg-mono">
                    {data.workers.audit_mode} /{" "}
                    {data.workers.stale_threshold_seconds}s
                  </dd>
                </div>
              </dl>
            </Card>

            <Card
              title="Queue & Event Processing Counts"
              subtitle="Individual events by lifecycle status"
            >
              <DistributionBarList
                total={data.metrics.total_events}
                emptyLabel="No events ingested yet."
                unitSingular="event"
                unitPlural="events"
                fixedPercentDecimals={2}
                segments={[
                  {
                    label: "EVALUATED",
                    count: data.metrics.evaluated_events,
                    tone: "success",
                  },
                  {
                    label: "PENDING",
                    count: data.metrics.pending_queue_depth,
                    tone: "info",
                  },
                  {
                    label: "PROCESSING",
                    count: data.metrics.processing_events,
                    tone: "warning",
                  },
                  {
                    label: "FAILED",
                    count: data.metrics.failed_events,
                    tone: "danger",
                  },
                  {
                    label: "DEAD_LETTER",
                    count: data.metrics.dead_letter_events,
                    tone: "danger",
                  },
                ]}
              />
            </Card>
          </div>

          <Card
            title={`Worker Heartbeats (${formatCount(data.workers.total_workers)} persisted)`}
            subtitle={`Evaluated at ${formatTimestamp(data.workers.observed_at)} · Stale threshold: > ${data.workers.stale_threshold_seconds}s`}
            headerAction={
              <div
                className="vg-filter-tabs"
                role="group"
                aria-label="Filter workers by status"
              >
                <button
                  type="button"
                  className={`vg-filter-tab ${
                    workerFilter === "current" ? "vg-filter-tab--active" : ""
                  }`}
                  onClick={() => setWorkerFilter("current")}
                >
                  Active &amp; Stale ({currentRows.length})
                </button>
                <button
                  type="button"
                  className={`vg-filter-tab ${
                    workerFilter === "active" ? "vg-filter-tab--active" : ""
                  }`}
                  onClick={() => setWorkerFilter("active")}
                >
                  Active ({activeRows.length})
                </button>
                <button
                  type="button"
                  className={`vg-filter-tab ${
                    workerFilter === "stale" ? "vg-filter-tab--active" : ""
                  }`}
                  onClick={() => setWorkerFilter("stale")}
                >
                  Stale ({staleRows.length})
                </button>
                <button
                  type="button"
                  className={`vg-filter-tab ${
                    workerFilter === "stopped" ? "vg-filter-tab--active" : ""
                  }`}
                  onClick={() => setWorkerFilter("stopped")}
                >
                  Stopped ({stoppedRows.length})
                </button>
              </div>
            }
          >
            {data.workers.workers.length === 0 ? (
              <EmptyState
                title="No worker heartbeats recorded"
                message={
                  data.workers.audit_mode === "async"
                    ? "No background worker has registered a heartbeat yet. Start at least one worker replica to drain PENDING events."
                    : "Audit mode is currently sync; background worker heartbeats appear here when async worker processes run."
                }
              />
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                <div className="vg-worker-legend">
                  <span>
                    <strong>Raw Status:</strong> Last persisted worker lifecycle
                    state.
                  </span>
                  <span>
                    <strong>Derived Health:</strong> Classified by comparing each
                    heartbeat against observation time (
                    <span className="vg-mono">
                      {formatTimestamp(data.workers.observed_at)}
                    </span>
                    ) and the{" "}
                    <span className="vg-mono">
                      {data.workers.stale_threshold_seconds}s
                    </span>{" "}
                    stale threshold.
                  </span>
                </div>

                {primaryRows.length === 0 ? (
                  <EmptyState
                    title="No workers in this status group"
                    message="Select another status filter above to inspect other persisted worker heartbeat records."
                  />
                ) : (
                  <WorkerHeartbeatTable
                    rows={primaryRows}
                    copiedWorkerId={copiedWorkerId}
                    onCopyWorkerId={(id) => void handleCopyWorkerId(id)}
                  />
                )}

                {workerFilter === "current" && stoppedRows.length > 0 && (
                  <details className="vg-collapsible">
                    <summary className="vg-collapsible-summary">
                      <span>
                        Stopped Historical Workers ({formatCount(stoppedRows.length)})
                      </span>
                      <span className="vg-inline-note">
                        Persisted stopped records (preserved for auditability)
                      </span>
                    </summary>
                    <div className="vg-collapsible-body" style={{ padding: 0 }}>
                      <WorkerHeartbeatTable
                        rows={stoppedRows}
                        copiedWorkerId={copiedWorkerId}
                        onCopyWorkerId={(id) => void handleCopyWorkerId(id)}
                      />
                    </div>
                  </details>
                )}
              </div>
            )}
          </Card>
        </>
        );
      })()}
    </PageContainer>
  );
}
