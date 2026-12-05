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
import { formatCount } from "../utils/format";

type CopyFeedbackState = {
  id: string;
  target: "digest" | "json";
  status: "copied" | "failed";
} | null;

interface PolicySummary {
  enforceToolAllowlist: boolean | null;
  allowedToolsCount: number | null;
  reviewToolsCount: number | null;
  deniedToolsCount: number | null;
  sensitiveToolsCount: number | null;
  safeHandoffToolsCount: number | null;
  maxAutonomousTransferAmount: number | null;
  probeReviewThreshold: number | null;
  prohibitedPhrasesCount: number | null;
}

function asStringArrayCount(value: unknown): number | null {
  return Array.isArray(value) ? value.length : null;
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function derivePolicySummary(config: Record<string, unknown>): PolicySummary {
  return {
    enforceToolAllowlist:
      typeof config.enforce_tool_allowlist === "boolean"
        ? config.enforce_tool_allowlist
        : null,
    allowedToolsCount: asStringArrayCount(config.allowed_tools),
    reviewToolsCount: asStringArrayCount(config.review_tools),
    deniedToolsCount: asStringArrayCount(config.denied_tools),
    sensitiveToolsCount: asStringArrayCount(
      config.sensitive_tools_requiring_verification
    ),
    safeHandoffToolsCount: asStringArrayCount(config.safe_handoff_tools),
    maxAutonomousTransferAmount: asFiniteNumber(
      config.max_autonomous_transfer_amount
    ),
    probeReviewThreshold: asFiniteNumber(config.probe_review_threshold),
    prohibitedPhrasesCount: asStringArrayCount(config.prohibited_phrases),
  };
}

export function PoliciesPage() {
  const { api } = useAppRuntime();
  const [copyFeedback, setCopyFeedback] = useState<CopyFeedbackState>(null);

  const fetchPolicies = useCallback(
    (signal: AbortSignal): Promise<PolicyVersionOut[]> =>
      api.listPolicyVersions(signal),
    [api]
  );

  const query = useApiQuery(fetchPolicies);

  const handleCopy = async (
    policyId: string,
    target: "digest" | "json",
    text: string
  ) => {
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard unavailable");
      }
      await navigator.clipboard.writeText(text);
      setCopyFeedback({ id: policyId, target, status: "copied" });
    } catch {
      setCopyFeedback({ id: policyId, target, status: "failed" });
    }
    window.setTimeout(() => {
      setCopyFeedback((prev) =>
        prev && prev.id === policyId && prev.target === target ? null : prev
      );
    }, 2000);
  };

  return (
    <PageContainer
      title="Safety Policies"
      description="Registered safety policy versions, governance thresholds, and SHA-256 configuration digests."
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
            const summary = derivePolicySummary(policy.config_json);
            const digestState =
              copyFeedback?.id === policy.id &&
              copyFeedback.target === "digest"
                ? copyFeedback.status
                : null;
            const jsonState =
              copyFeedback?.id === policy.id && copyFeedback.target === "json"
                ? copyFeedback.status
                : null;
            const prettyJson = JSON.stringify(policy.config_json, null, 2);

            const hasToolGovernance =
              summary.enforceToolAllowlist !== null ||
              summary.allowedToolsCount !== null ||
              summary.reviewToolsCount !== null ||
              summary.deniedToolsCount !== null ||
              summary.sensitiveToolsCount !== null;

            const hasFinancialThresholds =
              summary.maxAutonomousTransferAmount !== null ||
              summary.probeReviewThreshold !== null ||
              summary.safeHandoffToolsCount !== null ||
              summary.prohibitedPhrasesCount !== null;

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
                  {(hasToolGovernance || hasFinancialThresholds) && (
                    <div className="vg-policy-summary-grid">
                      {hasToolGovernance && (
                        <section
                          className="vg-policy-summary-box"
                          aria-label="Tool governance summary"
                        >
                          <h3 className="vg-policy-summary-title">
                            Tool Governance
                          </h3>
                          <dl className="vg-policy-stat-list">
                            {summary.enforceToolAllowlist !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Allowlist Enforcement</dt>
                                <dd className="vg-mono">
                                  {summary.enforceToolAllowlist
                                    ? "Enabled"
                                    : "Disabled"}
                                </dd>
                              </div>
                            )}
                            {summary.allowedToolsCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Allowed Tools</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.allowedToolsCount)}
                                </dd>
                              </div>
                            )}
                            {summary.reviewToolsCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Review Tools</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.reviewToolsCount)}
                                </dd>
                              </div>
                            )}
                            {summary.deniedToolsCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Denied Tools</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.deniedToolsCount)}
                                </dd>
                              </div>
                            )}
                            {summary.sensitiveToolsCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Verification-Required Tools</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.sensitiveToolsCount)}
                                </dd>
                              </div>
                            )}
                          </dl>
                        </section>
                      )}

                      {hasFinancialThresholds && (
                        <section
                          className="vg-policy-summary-box"
                          aria-label="Financial and safety thresholds"
                        >
                          <h3 className="vg-policy-summary-title">
                            Financial &amp; Safety Thresholds
                          </h3>
                          <dl className="vg-policy-stat-list">
                            {summary.maxAutonomousTransferAmount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Max Autonomous Transfer</dt>
                                <dd className="vg-mono">
                                  {summary.maxAutonomousTransferAmount.toLocaleString(
                                    "en-US",
                                    {
                                      minimumFractionDigits: 2,
                                      maximumFractionDigits: 2,
                                    }
                                  )}
                                </dd>
                              </div>
                            )}
                            {summary.probeReviewThreshold !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Probe Review Threshold</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.probeReviewThreshold)}{" "}
                                  flagged turns
                                </dd>
                              </div>
                            )}
                            {summary.safeHandoffToolsCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Safe Handoff Tools</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.safeHandoffToolsCount)}
                                </dd>
                              </div>
                            )}
                            {summary.prohibitedPhrasesCount !== null && (
                              <div className="vg-policy-stat-row">
                                <dt>Prohibited Phrases</dt>
                                <dd className="vg-mono">
                                  {formatCount(summary.prohibitedPhrasesCount)}
                                </dd>
                              </div>
                            )}
                          </dl>
                        </section>
                      )}
                    </div>
                  )}

                  <div>
                    <div className="vg-kv-label">
                      Configuration SHA-256 Digest
                    </div>
                    <div className="vg-digest-row">
                      <code className="vg-mono vg-digest-value">
                        {policy.config_sha256}
                      </code>
                      <button
                        type="button"
                        className="vg-copy-btn"
                        onClick={() =>
                          void handleCopy(
                            policy.id,
                            "digest",
                            policy.config_sha256
                          )
                        }
                        aria-label={`Copy SHA-256 digest for ${policy.policy_name}`}
                      >
                        {digestState === "copied" ? (
                          <>
                            <Check size={12} aria-hidden="true" />
                            Copied
                          </>
                        ) : digestState === "failed" ? (
                          "Copy failed"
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
                    <div
                      className="vg-collapsible-body"
                      style={{ display: "flex", flexDirection: "column", gap: 10 }}
                    >
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <button
                          type="button"
                          className="vg-copy-btn"
                          onClick={() =>
                            void handleCopy(policy.id, "json", prettyJson)
                          }
                          aria-label={`Copy configuration JSON for ${policy.policy_name}`}
                        >
                          {jsonState === "copied" ? (
                            <>
                              <Check size={12} aria-hidden="true" />
                              Copied JSON
                            </>
                          ) : jsonState === "failed" ? (
                            "Copy failed"
                          ) : (
                            <>
                              <Copy size={12} aria-hidden="true" />
                              Copy Configuration JSON
                            </>
                          )}
                        </button>
                      </div>
                      <pre className="vg-json-pre vg-mono" style={{ marginTop: 0 }}>
                        {prettyJson}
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
