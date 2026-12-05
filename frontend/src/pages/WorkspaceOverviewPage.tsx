import { useCallback } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import {
  INTEGRATED_API_ENDPOINTS,
  type ReadinessResult,
} from "../api/voiceguardApi";
import { Card } from "../components/ui/Card";
import { ErrorState, LoadingState } from "../components/ui/FeedbackStates";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type { HealthResponse } from "../types/api";
import { formatTimestamp } from "../utils/format";

interface ConnectivitySnapshot {
  health: HealthResponse;
  readiness: ReadinessResult;
  checkedAt: string;
}

export function WorkspaceOverviewPage() {
  const { api, config } = useAppRuntime();

  const fetchConnectivity = useCallback(
    async (signal: AbortSignal): Promise<ConnectivitySnapshot> => {
      const [health, readiness] = await Promise.all([
        api.getHealth(signal),
        api.getReady(signal),
      ]);
      return {
        health,
        readiness,
        checkedAt: new Date().toISOString(),
      };
    },
    [api]
  );

  const probe = useApiQuery(fetchConnectivity);

  const handleCheckConnectivity = () => {
    if (probe.isLoading) {
      return;
    }
    probe.refetch();
  };

  const renderReadinessBadge = () => {
    if (probe.isLoading && !probe.data) {
      return <StatusBadge tone="info">Probing…</StatusBadge>;
    }
    if (probe.error && !probe.data) {
      return (
        <StatusBadge tone="danger" showDot>
          Unreachable
        </StatusBadge>
      );
    }
    if (!probe.data) {
      return <StatusBadge tone="neutral">Idle</StatusBadge>;
    }
    if (probe.data.readiness.isReady) {
      return (
        <StatusBadge tone="success" showDot>
          Ready
        </StatusBadge>
      );
    }
    return (
      <StatusBadge tone="warning" showDot>
        {probe.data.readiness.payload.status.toUpperCase()}
      </StatusBadge>
    );
  };

  return (
    <PageContainer
      title="System Status"
      description="Live backend connectivity, readiness diagnostics, and technical runtime configuration."
      actions={
        <div className="vg-action-group">
          {probe.data && (
            <span className="vg-inline-note vg-mono">
              Last checked: {formatTimestamp(probe.data.checkedAt)}
            </span>
          )}
          <button
            type="button"
            className="vg-btn vg-btn--primary"
            onClick={handleCheckConnectivity}
            disabled={probe.isLoading}
            aria-busy={probe.isLoading}
          >
            <RefreshCw
              size={14}
              aria-hidden="true"
              className={probe.isLoading ? "vg-icon-spin" : undefined}
            />
            {probe.isLoading ? "Checking..." : "Check Connectivity"}
          </button>
        </div>
      }
    >
      <Card
        title="Backend Connectivity & Readiness"
        subtitle="Liveness (/health) verifies API process response; readiness (/ready) verifies database, critical policy, and worker availability."
        headerAction={renderReadinessBadge()}
      >
        {probe.isLoading && !probe.data && (
          <LoadingState
            label="Checking VoiceGuard API readiness…"
            detail={`Target: ${config.apiBaseUrl || "same-origin"} (timeout ${config.apiTimeoutMs} ms)`}
          />
        )}

        {!probe.isLoading && probe.error && !probe.data && (
          <ErrorState
            title={`API probe failed (${probe.error.kind})`}
            message={probe.error.message}
            onRetry={handleCheckConnectivity}
          />
        )}

        {probe.data && (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {probe.error && (
              <div
                className="vg-alert-banner vg-alert-banner--danger"
                role="alert"
              >
                <AlertTriangle size={16} aria-hidden="true" />
                <span>
                  Connectivity check failed ({probe.error.kind}):{" "}
                  {probe.error.message} Showing last verified snapshot from{" "}
                  {formatTimestamp(probe.data.checkedAt)}.
                </span>
              </div>
            )}

            <dl className="vg-kv-list">
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Service / Version</dt>
                <dd className="vg-kv-value vg-mono">
                  {probe.data.health.service} v{probe.data.health.version}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Readiness HTTP Status</dt>
                <dd className="vg-kv-value vg-mono">
                  HTTP {probe.data.readiness.httpStatus} (
                  {probe.data.readiness.payload.status})
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Database</dt>
                <dd className="vg-kv-value">
                  <StatusBadge
                    tone={
                      probe.data.readiness.payload.database_ready
                        ? "success"
                        : "danger"
                    }
                  >
                    {probe.data.readiness.payload.database_ready
                      ? "Connected"
                      : "Unavailable"}
                  </StatusBadge>
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Critical Policy</dt>
                <dd className="vg-kv-value vg-mono">
                  {probe.data.readiness.payload.critical_policy_ready
                    ? probe.data.readiness.payload.active_policy_version ??
                      "active"
                    : "UNAVAILABLE (fail-closed)"}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Audit Mode</dt>
                <dd className="vg-kv-value vg-mono">
                  {probe.data.readiness.payload.audit_mode}
                </dd>
              </div>
              <div className="vg-kv-item">
                <dt className="vg-kv-label">Active Workers</dt>
                <dd className="vg-kv-value vg-mono">
                  {probe.data.readiness.payload.active_workers}
                </dd>
              </div>
            </dl>
          </div>
        )}
      </Card>

      <div className="vg-alert-banner vg-alert-banner--warning" role="note">
        <AlertTriangle size={16} aria-hidden="true" />
        <span>
          <strong>Security Notice:</strong> Authentication and RBAC are not
          configured on this API. Do not expose this environment to untrusted
          networks.
        </span>
      </div>

      <details className="vg-collapsible">
        <summary className="vg-collapsible-summary">
          <span>Technical Details</span>
          <span className="vg-inline-note">
            Runtime configuration, API contracts (
            {INTEGRATED_API_ENDPOINTS.length}), and capability notes
          </span>
        </summary>
        <div
          className="vg-collapsible-body"
          style={{ display: "flex", flexDirection: "column", gap: 16 }}
        >
          <div className="vg-grid-2">
            <Card
              title="Runtime Configuration"
              subtitle="Loaded from Vite environment variables"
            >
              <dl className="vg-kv-list">
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">API Base URL</dt>
                  <dd className="vg-kv-value vg-mono">
                    {config.apiBaseUrl || "(same-origin relative)"}
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Environment</dt>
                  <dd className="vg-kv-value vg-mono">{config.appEnv}</dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Request Timeout</dt>
                  <dd className="vg-kv-value vg-mono">
                    {config.apiTimeoutMs} ms
                  </dd>
                </div>
                <div className="vg-kv-item">
                  <dt className="vg-kv-label">Backend Auth</dt>
                  <dd className="vg-kv-value">Not configured (local/trusted only)</dd>
                </div>
              </dl>
            </Card>

            <Card
              title="Technical Capability Notes"
              subtitle="Intentional backend boundaries reflected truthfully in the UI"
            >
              <ul
                style={{
                  margin: 0,
                  paddingLeft: 18,
                  color: "var(--vg-text-secondary)",
                }}
              >
                <li style={{ marginBottom: 8 }}>
                  <strong>Point-in-time metrics</strong> —{" "}
                  <code className="vg-mono">GET /api/v1/metrics</code> returns
                  current operational counters and percentiles without
                  time-bucketed history.
                </li>
                <li>
                  <strong>Authentication / RBAC</strong> — Authentication and
                  RBAC are not configured on this API. Do not expose this
                  environment to untrusted networks.
                </li>
              </ul>
            </Card>
          </div>

          <Card
            title="Integrated API Contracts"
            subtitle={`All ${INTEGRATED_API_ENDPOINTS.length} live FastAPI endpoints consumed by the console`}
          >
            <div className="vg-table-wrap">
              <table className="vg-table">
                <thead>
                  <tr>
                    <th>Method</th>
                    <th>Endpoint</th>
                    <th>Description</th>
                  </tr>
                </thead>
                <tbody>
                  {INTEGRATED_API_ENDPOINTS.map((ep) => (
                    <tr key={`${ep.method}-${ep.path}`}>
                      <td>
                        <StatusBadge
                          tone={ep.method === "GET" ? "info" : "neutral"}
                        >
                          {ep.method}
                        </StatusBadge>
                      </td>
                      <td className="vg-mono">{ep.path}</td>
                      <td>{ep.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      </details>
    </PageContainer>
  );
}
