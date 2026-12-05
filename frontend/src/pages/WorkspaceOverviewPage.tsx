import { useCallback } from "react";
import { RefreshCw } from "lucide-react";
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

interface ConnectivitySnapshot {
  health: HealthResponse;
  readiness: ReadinessResult;
}

export function WorkspaceOverviewPage() {
  const { api, config } = useAppRuntime();

  const fetchConnectivity = useCallback(
    async (signal: AbortSignal): Promise<ConnectivitySnapshot> => {
      const [health, readiness] = await Promise.all([
        api.getHealth(signal),
        api.getReady(signal),
      ]);
      return { health, readiness };
    },
    [api]
  );

  const probe = useApiQuery(fetchConnectivity);

  const renderReadinessBadge = () => {
    if (probe.isLoading) {
      return <StatusBadge tone="info">Probing…</StatusBadge>;
    }
    if (probe.error) {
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
        <button
          type="button"
          className="vg-btn vg-btn--primary"
          onClick={probe.refetch}
          disabled={probe.isLoading}
        >
          <RefreshCw size={14} aria-hidden="true" />
          Check Connectivity
        </button>
      }
    >
      <Card
        title="Backend Connectivity & Readiness"
        subtitle="Live probe against API liveness and readiness endpoints"
        headerAction={renderReadinessBadge()}
      >
        {probe.isLoading && (
          <LoadingState
            label="Checking VoiceGuard API readiness…"
            detail={`Target: ${config.apiBaseUrl || "same-origin"} (timeout ${config.apiTimeoutMs} ms)`}
          />
        )}

        {!probe.isLoading && probe.error && (
          <ErrorState
            title={`API probe failed (${probe.error.kind})`}
            message={probe.error.message}
            onRetry={probe.refetch}
          />
        )}

        {!probe.isLoading && !probe.error && probe.data && (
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
                  ? probe.data.readiness.payload.active_policy_version ?? "active"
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
        )}
      </Card>

      <details className="vg-collapsible">
        <summary className="vg-collapsible-summary">
          <span>Technical Details</span>
          <span className="vg-inline-note">
            Runtime configuration, API contracts ({INTEGRATED_API_ENDPOINTS.length}),
            and capability notes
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
                  <dd className="vg-kv-value">None configured on API</dd>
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
                  <strong>Authentication / RBAC</strong> — No authentication
                  middleware is active on the API; the client sends no
                  fabricated auth headers.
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
