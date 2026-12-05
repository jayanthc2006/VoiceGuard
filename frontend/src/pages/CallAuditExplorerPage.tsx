import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Check, ChevronLeft, ChevronRight, Copy, RefreshCw, Search } from "lucide-react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Card } from "../components/ui/Card";
import { DecisionBadge } from "../components/ui/DomainBadges";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/ui/FeedbackStates";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";
import { useAppRuntime } from "../context/runtimeContext";
import { useApiQuery } from "../hooks/useApiQuery";
import type { CallListResponse, CallStatus, Decision } from "../types/api";
import { formatCount, formatTimestamp } from "../utils/format";

const ALLOWED_PAGE_SIZES = [10, 25, 50] as const;

function parsePositiveInt(raw: string | null, fallback: number): number {
  const n = Number(raw);
  return Number.isInteger(n) && n >= 1 ? n : fallback;
}

function parseStatus(raw: string | null): CallStatus | "" {
  return raw === "ACTIVE" || raw === "ENDED" ? raw : "";
}

function parseDecision(raw: string | null): Decision | "" {
  return raw === "ALLOW" || raw === "REVIEW" || raw === "DENY" ? raw : "";
}

export function CallAuditExplorerPage() {
  const { api } = useAppRuntime();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const page = parsePositiveInt(searchParams.get("page"), 1);
  const pageSizeRaw = parsePositiveInt(searchParams.get("page_size"), 25);
  const pageSize = Math.min(100, pageSizeRaw);
  const search = searchParams.get("search") ?? "";
  const status = parseStatus(searchParams.get("status"));
  const decision = parseDecision(searchParams.get("decision"));

  const [searchInput, setSearchInput] = useState(search);
  const [copiedCallId, setCopiedCallId] = useState<string | null>(null);

  const handleCopyCallId = async (callId: string) => {
    try {
      await navigator.clipboard.writeText(callId);
      setCopiedCallId(callId);
      window.setTimeout(() => {
        setCopiedCallId((prev) => (prev === callId ? null : prev));
      }, 1800);
    } catch {
      // Clipboard API may be unavailable in restricted contexts; ignore silently.
    }
  };

  useEffect(() => {
    setSearchInput(search);
  }, [search]);

  const updateParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (v === null || v === "") {
        next.delete(k);
      } else {
        next.set(k, v);
      }
    }
    setSearchParams(next);
  };

  const fetchCalls = useCallback(
    (signal: AbortSignal): Promise<CallListResponse> =>
      api.listCalls(
        {
          page,
          page_size: pageSize,
          search: search || undefined,
          status: status || undefined,
          decision: decision || undefined,
        },
        signal
      ),
    [api, page, pageSize, search, status, decision]
  );

  const query = useApiQuery(fetchCalls);

  // Re-run whenever URL query params change
  useEffect(() => {
    query.refetch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, pageSize, search, status, decision]);

  const handleSearchSubmit = (e: FormEvent) => {
    e.preventDefault();
    updateParams({ search: searchInput.trim() || null, page: "1" });
  };

  const hasActiveFilters = Boolean(search || status || decision);

  return (
    <PageContainer
      title="Call Audit Explorer"
      description="Search, filter, and inspect call sessions, ordered event timelines, and policy findings."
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
      <Card>
        <form className="vg-toolbar" onSubmit={handleSearchSubmit} role="search">
          <div className="vg-field vg-field--grow">
            <label htmlFor="vg-call-search">Search Call ID or Agent ID</label>
            <input
              id="vg-call-search"
              type="search"
              className="vg-input"
              placeholder="e.g. call-001 or voice-agent-retail-01"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
            />
          </div>

          <div className="vg-field">
            <label htmlFor="vg-status-filter">Call Status</label>
            <select
              id="vg-status-filter"
              className="vg-select"
              value={status}
              onChange={(e) =>
                updateParams({ status: e.target.value || null, page: "1" })
              }
            >
              <option value="">All statuses</option>
              <option value="ACTIVE">ACTIVE</option>
              <option value="ENDED">ENDED</option>
            </select>
          </div>

          <div className="vg-field">
            <label htmlFor="vg-decision-filter">Highest Decision</label>
            <select
              id="vg-decision-filter"
              className="vg-select"
              value={decision}
              onChange={(e) =>
                updateParams({ decision: e.target.value || null, page: "1" })
              }
            >
              <option value="">All decisions</option>
              <option value="ALLOW">ALLOW</option>
              <option value="REVIEW">REVIEW</option>
              <option value="DENY">DENY</option>
            </select>
          </div>

          <div className="vg-field">
            <label htmlFor="vg-page-size">Page Size</label>
            <select
              id="vg-page-size"
              className="vg-select"
              value={String(pageSize)}
              onChange={(e) =>
                updateParams({ page_size: e.target.value, page: "1" })
              }
            >
              {ALLOWED_PAGE_SIZES.map((sz) => (
                <option key={sz} value={String(sz)}>
                  {sz} per page
                </option>
              ))}
            </select>
          </div>

          <button type="submit" className="vg-btn vg-btn--primary">
            <Search size={14} aria-hidden="true" />
            Search
          </button>

          {hasActiveFilters && (
            <button
              type="button"
              className="vg-btn"
              onClick={() => {
                setSearchInput("");
                setSearchParams(new URLSearchParams());
              }}
            >
              Clear Filters
            </button>
          )}
        </form>
      </Card>

      <Card
        title="Call Sessions"
        subtitle={
          query.data
            ? `${formatCount(query.data.total)} matching session(s)`
            : "Querying backend…"
        }
      >
        {query.isLoading && !query.data && (
          <LoadingState label="Loading call sessions…" />
        )}

        {!query.isLoading && query.error && (
          <ErrorState
            title={`Failed to load calls (${query.error.kind})`}
            message={query.error.message}
            onRetry={query.refetch}
          />
        )}

        {!query.error && query.data && query.data.items.length === 0 && (
          <EmptyState
            title="No matching call sessions"
            message={
              hasActiveFilters
                ? "No calls matched your current search or filter criteria."
                : "No call sessions have been recorded in VoiceGuard yet."
            }
          />
        )}

        {!query.error && query.data && query.data.items.length > 0 && (
          <>
            <div className="vg-table-wrap">
              <table className="vg-table">
                <thead>
                  <tr>
                    <th>External Call ID</th>
                    <th>Agent ID</th>
                    <th>Status</th>
                    <th>Highest Decision</th>
                    <th>Events</th>
                    <th>Findings</th>
                    <th>Last Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((call) => {
                    const detailUrl = `/audit/${encodeURIComponent(call.external_call_id)}`;
                    const isCopied = copiedCallId === call.external_call_id;
                    return (
                      <tr
                        key={call.call_session_id}
                        className="vg-table-row-clickable"
                        onClick={() => navigate(detailUrl)}
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            navigate(detailUrl);
                          }
                        }}
                      >
                        <td
                          className="vg-mono"
                          style={{ color: "var(--vg-accent-text)", fontWeight: 600 }}
                        >
                          <div className="vg-id-cell">
                            <span
                              className="vg-id-truncate"
                              title={call.external_call_id}
                            >
                              {call.external_call_id}
                            </span>
                            <button
                              type="button"
                              className="vg-copy-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleCopyCallId(call.external_call_id);
                              }}
                              onKeyDown={(e) => e.stopPropagation()}
                              aria-label={`Copy call ID ${call.external_call_id}`}
                              title={isCopied ? "Copied" : `Copy ${call.external_call_id}`}
                            >
                              {isCopied ? (
                                <Check size={11} aria-hidden="true" />
                              ) : (
                                <Copy size={11} aria-hidden="true" />
                              )}
                            </button>
                          </div>
                        </td>
                        <td className="vg-mono">
                          <span className="vg-id-truncate" title={call.agent_id}>
                            {call.agent_id}
                          </span>
                        </td>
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
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="vg-pagination" aria-label="Pagination">
              <span>
                Page <strong className="vg-mono">{query.data.page}</strong> of{" "}
                <strong className="vg-mono">
                  {Math.max(1, query.data.total_pages)}
                </strong>{" "}
                ({formatCount(query.data.total)} total)
              </span>
              <div className="vg-pagination-actions">
                <button
                  type="button"
                  className="vg-btn"
                  disabled={query.data.page <= 1}
                  onClick={() =>
                    updateParams({ page: String(Math.max(1, query.data!.page - 1)) })
                  }
                >
                  <ChevronLeft size={14} aria-hidden="true" />
                  Previous
                </button>
                <button
                  type="button"
                  className="vg-btn"
                  disabled={
                    query.data.total_pages === 0 ||
                    query.data.page >= query.data.total_pages
                  }
                  onClick={() =>
                    updateParams({ page: String(query.data!.page + 1) })
                  }
                >
                  Next
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
              </div>
            </div>
          </>
        )}
      </Card>
    </PageContainer>
  );
}
