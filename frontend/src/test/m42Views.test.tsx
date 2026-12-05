import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { ApiError } from "../api/errors";
import type { VoiceGuardApiClient } from "../api/voiceguardApi";
import { AppRuntimeProvider } from "../context/AppRuntimeContext";
import type {
  CallAuditResponse,
  CallListResponse,
  ObservabilityMetricsResponse,
  PolicyVersionOut,
} from "../types/api";

const sampleMetrics: ObservabilityMetricsResponse = {
  total_events: 1200,
  evaluated_events: 1185,
  failed_events: 3,
  pending_queue_depth: 10,
  processing_events: 2,
  retry_scheduled_events: 1,
  dead_letter_events: 0,
  total_retries_attempted: 4,
  active_workers: 2,
  throughput_events_per_sec: 53.92,
  latency_ms_p50: 4.12,
  latency_ms_p95: 12.85,
  latency_ms_p99: 21.4,
  labeled_samples: 100,
  accuracy: 1.0,
  precision: 1.0,
  recall: 1.0,
};

const sampleCallsPage1: CallListResponse = {
  items: [
    {
      call_session_id: "11111111-1111-1111-1111-111111111111",
      external_call_id: "call-deny-001",
      agent_id: "voice-agent-retail-01",
      status: "ENDED",
      highest_decision: "DENY",
      event_count: 3,
      finding_count: 1,
      started_at: "2026-12-05T10:00:00Z",
      ended_at: "2026-12-05T10:01:00Z",
      created_at: "2026-12-05T10:00:00Z",
      updated_at: "2026-12-05T10:01:00Z",
      latest_event_at: "2026-12-05T10:01:00Z",
    },
  ],
  total: 2,
  page: 1,
  page_size: 25,
  total_pages: 2,
};

const sampleAudit: CallAuditResponse = {
  call_session_id: "11111111-1111-1111-1111-111111111111",
  external_call_id: "call-deny-001",
  agent_id: "voice-agent-retail-01",
  highest_decision: "DENY",
  status: "ENDED",
  events: [
    {
      id: "ev-0",
      sequence_number: 0,
      event_type: "user_utterance",
      actor: "user",
      occurred_at: "2026-12-05T10:00:00Z",
      processing_status: "EVALUATED",
      event_decision: "ALLOW",
      retry_count: 0,
      last_error: null,
      failure_kind: null,
      next_retry_at: null,
      dead_lettered_at: null,
      dead_letter_reason: null,
    },
    {
      id: "ev-1",
      sequence_number: 1,
      event_type: "agent_utterance",
      actor: "agent",
      occurred_at: "2026-12-05T10:00:30Z",
      processing_status: "EVALUATED",
      event_decision: "DENY",
      retry_count: 0,
      last_error: null,
      failure_kind: null,
      next_retry_at: null,
      dead_lettered_at: null,
      dead_letter_reason: null,
    },
  ],
  findings: [
    {
      id: "f-1",
      rule_id: "DET-PII-001",
      decision: "DENY",
      severity: "CRITICAL",
      explanation: "Unmasked payment card number detected in agent utterance.",
      evidence: { match: "redacted" },
      is_critical: true,
      policy_version: "v1.0.0",
      created_at: "2026-12-05T10:00:31Z",
    },
  ],
};

const samplePolicies: PolicyVersionOut[] = [
  {
    id: "pol-1",
    policy_name: "voiceguard-core",
    version: "v1.0.0",
    is_active: true,
    is_critical: true,
    config_sha256: "3c46842bab0037f53dcb98d98d98c354bb8635ca3214d6f74c8c03b8a3a4baf5",
    config_json: { rules: ["DET-PII-001", "CTX-SEQ-001"] },
  },
];

const testConfig = {
  apiBaseUrl: "http://127.0.0.1:8000",
  appEnv: "test" as const,
  apiTimeoutMs: 5_000,
};

function makeApi(overrides: Partial<VoiceGuardApiClient> = {}): VoiceGuardApiClient {
  return {
    getHealth: vi.fn().mockResolvedValue({
      status: "ok",
      service: "VoiceGuard",
      version: "0.1.0",
    }),
    getReady: vi.fn().mockResolvedValue({
      httpStatus: 200,
      isReady: true,
      payload: {
        status: "ready",
        database_ready: true,
        critical_policy_ready: true,
        active_policy_version: "v1.0.0",
        audit_mode: "async",
        worker_ready: true,
        active_workers: 2,
      },
    }),
    getMetrics: vi.fn().mockResolvedValue(sampleMetrics),
    listWorkers: vi.fn().mockResolvedValue({
      workers: [],
      total_workers: 0,
      active_workers: 0,
      stale_workers: 0,
      stopped_workers: 0,
      stale_threshold_seconds: 15,
      audit_mode: "async",
      observed_at: "2026-12-05T10:00:00Z",
    }),
    ingestEvent: vi.fn(),
    listCalls: vi.fn().mockResolvedValue(sampleCallsPage1),
    getCallAudit: vi.fn().mockResolvedValue(sampleAudit),
    reconcileCallGap: vi.fn(),
    retryFailedEvents: vi.fn(),
    listPolicyVersions: vi.fn().mockResolvedValue(samplePolicies),
    evaluatePolicy: vi.fn(),
    ...overrides,
  };
}

describe("M4.2 Dashboard, Call Audit Explorer & Policy Registry", () => {
  it("renders Dashboard with real mocked metrics and handles API failure", async () => {
    const api = makeApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("1,200")).toBeInTheDocument();
    });
    expect(screen.getByText("53.92 ev/s")).toBeInTheDocument();
    expect(screen.getByText("12.85 ms")).toBeInTheDocument();
    expect(screen.getByText("call-deny-001")).toBeInTheDocument();

    // Error state check
    const failingApi = makeApi({
      getMetrics: vi.fn().mockRejectedValue(
        new ApiError({
          kind: "NETWORK",
          path: "/api/v1/metrics",
          message: "Backend unreachable",
        })
      ),
    });
    render(
      <AppRuntimeProvider api={failingApi} config={testConfig}>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Backend unreachable");
  });

  it("displays Dashboard decision distribution as call-session counts distinct from event counts", async () => {
    const listCalls = vi.fn().mockImplementation(async (params?: { decision?: string }) => {
      if (params?.decision === "ALLOW") {
        return { ...sampleCallsPage1, items: [], total: 3, total_pages: 3 };
      }
      if (params?.decision === "REVIEW") {
        return { ...sampleCallsPage1, items: [], total: 1, total_pages: 1 };
      }
      if (params?.decision === "DENY") {
        return { ...sampleCallsPage1, items: [], total: 1, total_pages: 1 };
      }
      return { ...sampleCallsPage1, total: 5, total_pages: 1 };
    });
    const api = makeApi({ listCalls });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(
        screen.getByText("Call Session Decision Distribution")
      ).toBeInTheDocument();
    });

    expect(
      screen.getByText(
        /Call sessions grouped by CallSession\.highest_decision \(not individual event counts\)/i
      )
    ).toBeInTheDocument();
    expect(screen.getByText("3 calls (60.0%)")).toBeInTheDocument();
    expect(screen.getAllByText("1 call (20.0%)")).toHaveLength(2);
    expect(screen.getByText("1,185 events (98.8%)")).toBeInTheDocument();

    expect(listCalls).toHaveBeenCalledWith(
      { page: 1, page_size: 1, decision: "ALLOW" },
      expect.anything()
    );
    expect(listCalls).toHaveBeenCalledWith(
      { page: 1, page_size: 1, decision: "REVIEW" },
      expect.anything()
    );
    expect(listCalls).toHaveBeenCalledWith(
      { page: 1, page_size: 1, decision: "DENY" },
      expect.anything()
    );
  });

  it("shows idle throughput state and precise small nonzero percentages on Dashboard", async () => {
    const api = makeApi({
      getMetrics: vi.fn().mockResolvedValue({
        ...sampleMetrics,
        total_events: 146523,
        evaluated_events: 146473,
        pending_queue_depth: 50,
        processing_events: 0,
        failed_events: 0,
        dead_letter_events: 0,
        throughput_events_per_sec: 0,
        active_workers: 2,
      }),
    });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("146,523")).toBeInTheDocument();
    });
    expect(screen.getByText("Idle · 2 active workers")).toBeInTheDocument();
    // 50 / 146,523 = 0.0341% -> must display 0.03%, never rounded down to 0.0%
    expect(screen.getByText("50 events (0.03%)")).toBeInTheDocument();
  });

  it("renders 0.0005 throughput as <0.01 ev/s and never 0.00 ev/s on Dashboard", async () => {
    const api = makeApi({
      getMetrics: vi.fn().mockResolvedValue({
        ...sampleMetrics,
        throughput_events_per_sec: 0.0005,
        processing_events: 0,
        active_workers: 2,
      }),
    });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("<0.01 ev/s")).toBeInTheDocument();
    });
    expect(screen.queryByText("0.00 ev/s")).not.toBeInTheDocument();
  });

  it("supports search, filters, pagination, and clicking into Call Audit Detail", async () => {
    const user = userEvent.setup();
    const listCalls = vi.fn().mockResolvedValue(sampleCallsPage1);
    const getCallAudit = vi.fn().mockResolvedValue(sampleAudit);
    const api = makeApi({ listCalls, getCallAudit });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/audit"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("call-deny-001")).toBeInTheDocument();
    });

    // Apply search + filters
    await user.type(screen.getByLabelText(/Search Call ID/i), "call-deny");
    await user.click(screen.getByRole("button", { name: /^Search$/i }));
    await waitFor(() => {
      expect(listCalls).toHaveBeenCalledWith(
        expect.objectContaining({ search: "call-deny", page: 1 }),
        expect.anything()
      );
    });

    await user.selectOptions(screen.getByLabelText(/Highest Decision/i), "DENY");
    await waitFor(() => {
      expect(listCalls).toHaveBeenCalledWith(
        expect.objectContaining({ decision: "DENY", page: 1 }),
        expect.anything()
      );
    });

    // Pagination Next
    await user.click(screen.getByRole("button", { name: /Next/i }));
    await waitFor(() => {
      expect(listCalls).toHaveBeenCalledWith(
        expect.objectContaining({ page: 2 }),
        expect.anything()
      );
    });

    // Click row to open Audit Detail
    await user.click(screen.getByText("call-deny-001"));
    await waitFor(() => {
      expect(screen.getByText("DET-PII-001")).toBeInTheDocument();
    });
    expect(
      screen.getByText(/Unmasked payment card number detected/i)
    ).toBeInTheDocument();
    expect(screen.getByText("seq 0")).toBeInTheDocument();
    expect(screen.getByText("seq 1")).toBeInTheDocument();
  });

  it("renders 404 ErrorState for missing call audit", async () => {
    const api = makeApi({
      getCallAudit: vi.fn().mockRejectedValue(
        new ApiError({
          kind: "HTTP",
          status: 404,
          path: "/api/v1/calls/missing-call/audit",
          message: "Call 'missing-call' not found",
        })
      ),
    });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/audit/missing-call"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Call session not found/i);
  });

  it("renders read-only Policy Registry versions", async () => {
    const api = makeApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/policies"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("voiceguard-core")).toBeInTheDocument();
    });
    expect(screen.getByText("v1.0.0")).toBeInTheDocument();
    expect(screen.getByText("ACTIVE")).toBeInTheDocument();
    expect(screen.getByText("CRITICAL")).toBeInTheDocument();
    expect(
      screen.getByText(/3c46842bab0037f53dcb98d98d98c354bb8635ca3214d6f74c8c03b8a3a4baf5/)
    ).toBeInTheDocument();
  });
});
