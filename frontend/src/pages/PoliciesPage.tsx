import { useCallback, useState } from "react";
import { Check, Copy, RefreshCw, ShieldCheck } from "lucide-react";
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
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const fetchPolicies = useCallback(
    (signal: AbortSignal): Promise<PolicyVersionOut[]> =>
      api.listPolicyVersions(signal),
    [api]
  );

  const query = useApiQuery(fetchPolicies);

  const handleCopyDigest = async (policyId: string, digest: string) => {
    try {
      await navigator.clipboard.writeText(digest);
      setCopiedId(policyId);
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === policyId ? null : prev));
      }, 1800);
    } catch {
      // Clipboard API may be unavailable in restricted contexts; ignore silently.
    }
  };

  return (
    <PageContainer
      title="Safety Policies"
      description="Registered safety policy versions, activation status, and SHA-256 configuration digests."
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
      {query.isLoading && !query.data && (
        <Card>
          <LoadingState label="Loading registered policy versions…" />
        </Card>
      )}

      {!query.isLoading && query.error && (
        <Card>
          <ErrorState
            title={`Failed to load policy versions (${query.error.kind})`}
            message={query.error.message}
            onRetry={query.refetch}
          />
        </Card>
      )}

      {!query.error && query.data && query.data.length === 0 && (
        <Card>
          <EmptyState
            title="No policy versions registered"
            message="No persisted safety policies are currently registered in the backend."
          />
        </Card>
      )}

      {!query.error && query.data && query.data.length > 0 && (
        <div className="vg-timeline">
          {query.data.map((policy) => {
            const isCopied = copiedId === policy.id;
            return (
              <Card
                key={policy.id}
                title={policy.policy_name}
                subtitle={`Version ${policy.version} · Policy ID ${policy.id}`}
                headerAction={
                  <div className="vg-action-group">
                    <StatusBadge
                      tone={policy.is_active ? "success" : "neutral"}
                      showDot
                    >
                      {policy.is_active ? "ACTIVE" : "INACTIVE"}
                    </StatusBadge>
                    {policy.is_critical && (
                      <StatusBadge tone="danger">CRITICAL</StatusBadge>
                    )}
                  </div>
                }
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                  <div>
                    <div className="vg-kv-label">Configuration SHA-256 Digest</div>
                    <div className="vg-digest-row">
                      <code className="vg-mono vg-digest-value">
                        {policy.config_sha256}
                      </code>
                      <button
                        type="button"
                        className="vg-copy-btn"
                        onClick={() =>
                          void handleCopyDigest(policy.id, policy.config_sha256)
                        }
                        aria-label={`Copy SHA-256 digest for ${policy.policy_name}`}
                      >
                        {isCopied ? (
                          <>
                            <Check size={12} aria-hidden="true" />
                            Copied
                          </>
                        ) : (
                          <>
                            <Copy size={12} aria-hidden="true" />
                            Copy
                          </>
                        )}
                      </button>
                    </div>
                  </div>

                  <details className="vg-collapsible">
                    <summary className="vg-collapsible-summary">
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 8,
                        }}
                      >
                        <ShieldCheck size={15} aria-hidden="true" />
                        Inspect Policy Configuration JSON
                      </span>
                      <span className="vg-inline-note vg-mono">
                        {policy.version}
                      </span>
                    </summary>
                    <div className="vg-collapsible-body">
                      <pre className="vg-json-pre vg-mono" style={{ marginTop: 0 }}>
                        {JSON.stringify(policy.config_json, null, 2)}
                      </pre>
                    </div>
                  </details>
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </PageContainer>
  );
}
