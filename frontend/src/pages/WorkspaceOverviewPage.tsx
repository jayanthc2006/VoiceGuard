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
      title="VoiceGuard Foundation Workspace"
      description="M4.1 establishes the React + TypeScript application shell, centralized FastAPI client, and typed backend contracts. Dashboard analytics, call audit exploration, and worker monitoring follow in M4.2 and M4.3."
      actions={
        <button
          type="button"
          className="vg-btn vg-btn--primary"
          onClick={probe.refetch}
          disabled={probe.isLoading}
        >
          <RefreshCw size={14} aria-hidden="true" />
          Check Backend Connectivity
        </button>
      }
    >
      <Card
        title="Backend Connectivity & Readiness"
        subtitle="Live probe against GET /health and GET /ready"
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

      <div className="vg-grid-2">
        <Card
          title="Runtime Configuration"
          subtitle="Loaded from Vite environment variables (no hardcoded production URLs)"
        >
          <dl className="vg-kv-list">
            <div className="vg-kv-item">
              <dt className="vg-kv-label">VITE_API_BASE_URL</dt>
              <dd className="vg-kv-value vg-mono">
                {config.apiBaseUrl || "(same-origin relative)"}
              </dd>
            </div>
            <div className="vg-kv-item">
              <dt className="vg-kv-label">VITE_APP_ENV</dt>
              <dd className="vg-kv-value vg-mono">{config.appEnv}</dd>
            </div>
            <div className="vg-kv-item">
              <dt className="vg-kv-label">VITE_API_TIMEOUT_MS</dt>
              <dd className="vg-kv-value vg-mono">{config.apiTimeoutMs} ms</dd>
            </div>
            <div className="vg-kv-item">
              <dt className="vg-kv-label">Backend Auth</dt>
              <dd className="vg-kv-value">None configured on API</dd>
            </div>
          </dl>
        </Card>

        <Card
          title="Documented Backend API Gaps"
          subtitle="Endpoints not yet implemented on FastAPI (never mocked in production)"
        >
          <ul style={{ margin: 0, paddingLeft: 18, color: "var(--vg-text-secondary)" }}>
            <li style={{ marginBottom: 8 }}>
              <code className="vg-mono">GET /api/v1/calls</code> — No paginated
              call-session listing endpoint exists yet; calls are currently
              retrieved by exact <code className="vg-mono">external_call_id</code>.
            </li>
            <li style={{ marginBottom: 8 }}>
              <code className="vg-mono">GET /api/v1/workers</code> — No
              per-worker heartbeat breakdown endpoint exists yet; only aggregate{" "}
              <code className="vg-mono">active_workers</code> is exposed.
            </li>
            <li>
              <strong>Authentication / RBAC</strong> — No auth middleware is
              active on FastAPI; frontend client avoids fabricated auth headers.
            </li>
          </ul>
        </Card>
      </div>

      <Card
        title="Integrated FastAPI Contracts"
        subtitle="All 9 real backend endpoints typed in src/api/voiceguardApi.ts"
      >
        <div className="vg-table-wrap">
          <table className="vg-table">
            <thead>
              <tr>
                <th>Method</th>
                <th>Endpoint</th>
                <th>Description</th>
                <th>UI Scope</th>
              </tr>
            </thead>
            <tbody>
              {INTEGRATED_API_ENDPOINTS.map((ep) => (
                <tr key={`${ep.method}-${ep.path}`}>
                  <td>
                    <StatusBadge tone={ep.method === "GET" ? "info" : "neutral"}>
                      {ep.method}
                    </StatusBadge>
                  </td>
                  <td className="vg-mono">{ep.path}</td>
                  <td>{ep.summary}</td>
                  <td>
                    <StatusBadge
                      tone={ep.milestone === "M4.1" ? "success" : "neutral"}
                    >
                      {ep.milestone}
                    </StatusBadge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </PageContainer>
  );
}
