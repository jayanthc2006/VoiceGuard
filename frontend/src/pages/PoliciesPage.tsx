import { useCallback } from "react";
import { RefreshCw } from "lucide-react";
import { Card } from "../components/ui/Card";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/ui/FeedbackStates";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type { PolicyVersionOut } from "../types/api";

export function PoliciesPage() {
  const { api } = useAppRuntime();

  const fetchPolicies = useCallback(
    (signal: AbortSignal): Promise<PolicyVersionOut[]> =>
      api.listPolicyVersions(signal),
    [api]
  );

  const query = useApiQuery(fetchPolicies);

  return (
    <PageContainer
      title="Safety Policy Registry"
      description="Read-only registry of persisted safety policy versions and SHA-256 configuration digests from GET /api/v1/policies/versions."
      actions={
        <button
          type="button"
          className="vg-btn vg-btn--primary"
          onClick={query.refetch}
          disabled={query.isLoading}
        >
          <RefreshCw size={14} aria-hidden="true" />
          Refresh
        </button>
      }
    >
      <Card
        title="Registered Policy Versions"
        subtitle="Read-only view — policy authoring and mutation are intentionally excluded in M4.2"
      >
        {query.isLoading && !query.data && (
          <LoadingState label="Loading registered policy versions…" />
        )}

        {!query.isLoading && query.error && (
          <ErrorState
            title={`Failed to load policy versions (${query.error.kind})`}
            message={query.error.message}
            onRetry={query.refetch}
          />
        )}

        {!query.error && query.data && query.data.length === 0 && (
          <EmptyState
            title="No policy versions registered"
            message="No policy_versions rows were returned by GET /api/v1/policies/versions."
          />
        )}

        {!query.error && query.data && query.data.length > 0 && (
          <div className="vg-timeline">
            {query.data.map((policy) => (
              <article className="vg-timeline-item" key={policy.id}>
                <div className="vg-timeline-head">
                  <div className="vg-timeline-meta">
                    <strong>{policy.policy_name}</strong>
                    <span className="vg-seq-pill">{policy.version}</span>
                    <StatusBadge tone={policy.is_active ? "success" : "neutral"}>
                      {policy.is_active ? "ACTIVE" : "INACTIVE"}
                    </StatusBadge>
                    {policy.is_critical && (
                      <StatusBadge tone="danger">CRITICAL</StatusBadge>
                    )}
                  </div>
                  <span className="vg-inline-note vg-mono">ID: {policy.id}</span>
                </div>

                <div className="vg-inline-note vg-mono">
                  SHA-256: {policy.config_sha256}
                </div>

                <details>
                  <summary
                    style={{
                      cursor: "pointer",
                      fontSize: 12.5,
                      color: "var(--vg-accent-text)",
                    }}
                  >
                    Inspect policy config JSON
                  </summary>
                  <pre className="vg-json-pre vg-mono">
                    {JSON.stringify(policy.config_json, null, 2)}
                  </pre>
                </details>
              </article>
            ))}
          </div>
        )}
      </Card>
    </PageContainer>
  );
}
