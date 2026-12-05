import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { ApiError } from "../api/errors";
import type { VoiceGuardApiClient } from "../api/voiceguardApi";
import { EmptyState, LoadingState } from "../components/ui/FeedbackStates";
import { AppRuntimeProvider } from "../context/AppRuntimeContext";

function createMockApi(
  overrides: Partial<VoiceGuardApiClient> = {}
): VoiceGuardApiClient {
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
    getMetrics: vi.fn().mockResolvedValue({
      total_events: 0,
      evaluated_events: 0,
      failed_events: 0,
      pending_queue_depth: 0,
      processing_events: 0,
      retry_scheduled_events: 0,
      dead_letter_events: 0,
      total_retries_attempted: 0,
      active_workers: 2,
      throughput_events_per_sec: 0,
      latency_ms_p50: 0,
      latency_ms_p95: 0,
      latency_ms_p99: 0,
      labeled_samples: 0,
      accuracy: null,
      precision: null,
      recall: null,
    }),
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

const testConfig = {
  apiBaseUrl: "http://127.0.0.1:8000",
  appEnv: "test" as const,
  apiTimeoutMs: 5_000,
};

describe("VoiceGuard Application Shell, Navigation & Product Polish", () => {
  it("opens Safety Overview Dashboard on / with zero internal milestone labels", async () => {
    const api = createMockApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    expect(screen.getByText("VoiceGuard")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Safety Overview" })
    ).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("Total Calls")).toBeInTheDocument();
    });

    // Internal milestone labels and sidebar API footer must never appear in product UI
    expect(screen.queryByText(/\bM4\.[123]\b/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Iteration:/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/API: http:\/\/127\.0\.0\.1:8000/i)).not.toBeInTheDocument();
  });

  it("renders EVALUATOR DEMO environment badge when appEnv is demo", async () => {
    const api = createMockApi();
    render(
      <AppRuntimeProvider api={api} config={{ ...testConfig, appEnv: "demo" }}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    expect(screen.getByText("EVALUATOR DEMO")).toBeInTheDocument();
  });

  it("renders System Status at /system with connectivity diagnostics and retry recovery", async () => {
    const user = userEvent.setup();
    const getHealth = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError({
          kind: "NETWORK",
          path: "/health",
          message: "Unable to reach VoiceGuard API at http://127.0.0.1:8000/health.",
        })
      )
      .mockResolvedValueOnce({
        status: "ok",
        service: "VoiceGuard",
        version: "0.1.0",
      });

    const api = createMockApi({ getHealth });
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/system"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    expect(
      screen.getByRole("heading", { name: "System Status" })
    ).toBeInTheDocument();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/API probe failed \(NETWORK\)/);

    await user.click(screen.getByRole("button", { name: /Retry request/i }));

    await waitFor(() => {
      expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    });
    expect(screen.getByText("Technical Details")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent(
      /Authentication and RBAC are not configured on this API\. Do not expose this environment to untrusted networks\./i
    );
    expect(getHealth).toHaveBeenCalledTimes(2);
  });

  it("keeps System Status mounted without flicker during delayed connectivity checks and preserves snapshot on error", async () => {
    const user = userEvent.setup();
    let resolveHealth!: (value: { status: string; service: string; version: string }) => void;
    let resolveReady!: (value: Awaited<ReturnType<VoiceGuardApiClient["getReady"]>>) => void;

    const getHealth = vi
      .fn()
      .mockResolvedValueOnce({ status: "ok", service: "VoiceGuard", version: "0.1.0" })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveHealth = resolve;
          })
      )
      .mockRejectedValueOnce(
        new ApiError({
          kind: "NETWORK",
          path: "/health",
          message: "Temporary disconnect",
        })
      );

    const getReady = vi
      .fn()
      .mockResolvedValueOnce({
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
      })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveReady = resolve;
          })
      )
      .mockRejectedValueOnce(
        new ApiError({
          kind: "NETWORK",
          path: "/ready",
          message: "Temporary disconnect",
        })
      );

    const api = createMockApi({ getHealth, getReady });
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/system"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    });

    const checkBtn = screen.getByRole("button", { name: /Check Connectivity/i });
    await user.click(checkBtn);

    // Existing readiness card content must remain visible while checking (no blanking/flicker)
    expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    expect(screen.getByText("Connected")).toBeInTheDocument();
    expect(screen.queryByText(/Checking VoiceGuard API readiness/i)).not.toBeInTheDocument();

    const checkingBtn = screen.getByRole("button", { name: /Checking\.\.\./i });
    expect(checkingBtn).toBeDisabled();

    // Repeated clicks while in flight must not dispatch overlapping requests
    await user.click(checkingBtn);
    expect(getHealth).toHaveBeenCalledTimes(2);
    expect(getReady).toHaveBeenCalledTimes(2);

    // Resolve delayed check with updated active_workers = 3
    resolveHealth({ status: "ok", service: "VoiceGuard", version: "0.1.0" });
    resolveReady({
      httpStatus: 200,
      isReady: true,
      payload: {
        status: "ready",
        database_ready: true,
        critical_policy_ready: true,
        active_policy_version: "v1.0.0",
        audit_mode: "async",
        worker_ready: true,
        active_workers: 3,
      },
    });

    await waitFor(() => {
      expect(screen.getByText("3")).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /Check Connectivity/i })).toBeEnabled();

    // Subsequent failure shows inline alert while keeping last good snapshot mounted
    await user.click(screen.getByRole("button", { name: /Check Connectivity/i }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Temporary disconnect/i);
    expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    expect(screen.getByText("Connected")).toBeInTheDocument();
  });

  it("navigates across primary and secondary console routes cleanly", async () => {
    const user = userEvent.setup();
    const api = createMockApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    await user.click(screen.getByRole("link", { name: /Call Audit/i }));
    expect(
      screen.getByRole("heading", { name: "Call Audit Explorer" })
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText(/No matching call sessions/i)).toBeInTheDocument();
    });

    await user.click(screen.getByRole("link", { name: /Workers & Queue/i }));
    expect(
      screen.getByRole("heading", { name: "Workers & Queue" })
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen.getByText(/No worker heartbeats recorded/i)
      ).toBeInTheDocument();
    });

    await user.click(screen.getByRole("link", { name: /System Status/i }));
    expect(
      screen.getByRole("heading", { name: "System Status" })
    ).toBeInTheDocument();
  });

  it("manages mobile drawer close button, Escape dismissal, and focus restoration", async () => {
    const user = userEvent.setup();
    const api = createMockApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    const openBtn = screen.getByRole("button", { name: /Open navigation menu/i });
    const closeBtn = screen.getByRole("button", { name: /Close navigation menu/i });

    expect(openBtn).toHaveAttribute("aria-expanded", "false");

    await user.click(openBtn);
    expect(openBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("dialog", { name: /Primary navigation/i })).toBeInTheDocument();
    expect(closeBtn).toHaveFocus();

    // Closing via drawer close button restores focus to trigger
    await user.click(closeBtn);
    expect(openBtn).toHaveAttribute("aria-expanded", "false");
    expect(openBtn).toHaveFocus();

    // Reopen and close via Escape
    await user.click(openBtn);
    expect(closeBtn).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(openBtn).toHaveAttribute("aria-expanded", "false");
    expect(openBtn).toHaveFocus();
  });

  it("renders standalone LoadingState and EmptyState primitives", () => {
    render(
      <div>
        <LoadingState label="Syncing policies…" />
        <EmptyState title="No findings" message="No policy violations recorded." />
      </div>
    );
    expect(screen.getByText("Syncing policies…")).toBeInTheDocument();
    expect(screen.getByText("No findings")).toBeInTheDocument();
  });
});
