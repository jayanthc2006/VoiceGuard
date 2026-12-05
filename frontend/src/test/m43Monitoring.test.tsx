import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { ApiError } from "../api/errors";
import type { VoiceGuardApiClient } from "../api/voiceguardApi";
import { AppRuntimeProvider } from "../context/AppRuntimeContext";
import type {
  ObservabilityMetricsResponse,
  WorkerListResponse,
} from "../types/api";

const sampleMetrics: ObservabilityMetricsResponse = {
  total_events: 500,
  evaluated_events: 480,
  failed_events: 2,
  pending_queue_depth: 15,
  processing_events: 2,
  retry_scheduled_events: 1,
  dead_letter_events: 1,
  total_retries_attempted: 3,
  active_workers: 1,
  throughput_events_per_sec: 44.5,
  latency_ms_p50: 3.1,
  latency_ms_p95: 9.4,
  latency_ms_p99: 18.2,
  labeled_samples: 0,
  accuracy: null,
  precision: null,
  recall: null,
};

const mixedWorkers: WorkerListResponse = {
  workers: [
    {
      worker_id: "worker-alpha-01",
      status: "RUNNING",
      health_status: "HEALTHY",
      is_stale: false,
      heartbeat_age_seconds: 2.3,
      started_at: "2026-12-05T09:00:00Z",
      last_heartbeat_at: "2026-12-05T10:00:00Z",
      processed_count: 350,
      failed_count: 1,
      last_error: null,
    },
    {
      worker_id: "worker-beta-02",
      status: "RUNNING",
      health_status: "STALE",
      is_stale: true,
      heartbeat_age_seconds: 64.5,
      started_at: "2026-12-05T08:30:00Z",
      last_heartbeat_at: "2026-12-05T09:58:58Z",
      processed_count: 130,
      failed_count: 2,
      last_error: "DB pool timeout",
    },
    {
      worker_id: "worker-old-03",
      status: "STOPPED",
      health_status: "STOPPED",
      is_stale: false,
      heartbeat_age_seconds: 3600,
      started_at: "2026-12-05T07:00:00Z",
      last_heartbeat_at: "2026-12-05T09:00:00Z",
      processed_count: 500,
      failed_count: 0,
      last_error: null,
    },
  ],
  total_workers: 3,
  active_workers: 1,
  stale_workers: 1,
  stopped_workers: 1,
  stale_threshold_seconds: 15,
  audit_mode: "async",
  observed_at: "2026-12-05T10:00:02Z",
};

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
        active_workers: 1,
      },
    }),
    getMetrics: vi.fn().mockResolvedValue(sampleMetrics),
    listWorkers: vi.fn().mockResolvedValue(mixedWorkers),
    ingestEvent: vi.fn(),
    listCalls: vi.fn().mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 25,
      total_pages: 0,
    }),
    getCallAudit: vi.fn(),
    reconcileCallGap: vi.fn(),
    retryFailedEvents: vi.fn(),
    listPolicyVersions: vi.fn().mockResolvedValue([]),
    evaluatePolicy: vi.fn(),
    ...overrides,
  };
}

describe("M4.3 Operational Monitoring Page", () => {
  it("renders API readiness, queue metrics, per-worker heartbeats, and stale warning banner", async () => {
    const api = makeApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/monitoring"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("worker-alpha-01")).toBeInTheDocument();
    });

    expect(screen.getByText("worker-beta-02")).toBeInTheDocument();
    expect(screen.getByText("HEALTHY")).toBeInTheDocument();
    expect(screen.getByText("STALE")).toBeInTheDocument();
    expect(screen.getByText("2.3s")).toBeInTheDocument();
    expect(screen.getByText("1m 5s")).toBeInTheDocument();
    expect(screen.getByText("DB pool timeout")).toBeInTheDocument();
    expect(screen.getByText("44.50 ev/s")).toBeInTheDocument();
    expect(screen.getByText("480 events (96.00%)")).toBeInTheDocument();

    // Stale worker alert banner distinguishes stale records from currently healthy workers
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      /1 worker record has a stale heartbeat\. The 1 currently active worker is healthy\./i
    );
    expect(screen.getByText(/Raw Status:/i)).toBeInTheDocument();
    expect(screen.getByText(/Derived Health:/i)).toBeInTheDocument();

    // Stopped historical records are preserved in a collapsible section
    expect(screen.getByText(/Stopped Historical Workers \(1\)/i)).toBeInTheDocument();

    // Filter tabs work cleanly
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /^Active \(1\)$/i }));
    expect(screen.getByText("worker-alpha-01")).toBeInTheDocument();
    expect(screen.queryByText("worker-beta-02")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^Stopped \(1\)$/i }));
    expect(screen.getByText("worker-old-03")).toBeInTheDocument();

    // Conservative auto-refresh toggle defaults to unchecked
    const autoRefresh = screen.getByLabelText(/Auto-refresh \(15s\)/i);
    expect(autoRefresh).not.toBeChecked();
  });

  it("renders degraded async alert and empty state when zero workers are registered", async () => {
    const api = makeApi({
      getReady: vi.fn().mockResolvedValue({
        httpStatus: 503,
        isReady: false,
        payload: {
          status: "degraded",
          database_ready: true,
          critical_policy_ready: true,
          active_policy_version: "v1.0.0",
          audit_mode: "async",
          worker_ready: false,
          active_workers: 0,
        },
      }),
      listWorkers: vi.fn().mockResolvedValue({
        workers: [],
        total_workers: 0,
        active_workers: 0,
        stale_workers: 0,
        stopped_workers: 0,
        stale_threshold_seconds: 15,
        audit_mode: "async",
        observed_at: "2026-12-05T10:00:02Z",
      }),
    });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/monitoring"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("No worker heartbeats recorded")).toBeInTheDocument();
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      /Async audit mode is active with zero healthy workers/i
    );
  });

  it("handles API failure gracefully and recovers on retry", async () => {
    const user = userEvent.setup();
    const listWorkers = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError({
          kind: "NETWORK",
          path: "/api/v1/workers",
          message: "API unavailable",
        })
      )
      .mockResolvedValueOnce(mixedWorkers);
    const api = makeApi({ listWorkers });

    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/monitoring"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(/API unavailable/i);

    await user.click(screen.getByRole("button", { name: /Retry request/i }));

    await waitFor(() => {
      expect(screen.getByText("worker-alpha-01")).toBeInTheDocument();
    });
    expect(listWorkers).toHaveBeenCalledTimes(2);
  });

  it("renders 0.0005 throughput as <0.01 ev/s consistently on Workers & Queue", async () => {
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
        <MemoryRouter initialEntries={["/monitoring"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("<0.01 ev/s")).toBeInTheDocument();
    });
    expect(screen.queryByText("0.00 ev/s")).not.toBeInTheDocument();
  });
});
