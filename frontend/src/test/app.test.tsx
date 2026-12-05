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
    getMetrics: vi.fn(),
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
    listPolicyVersions: vi.fn(),
    evaluatePolicy: vi.fn(),
    ...overrides,
  };
}

const testConfig = {
  apiBaseUrl: "http://127.0.0.1:8000",
  appEnv: "test" as const,
  apiTimeoutMs: 5_000,
};

describe("VoiceGuard M4.1 Application Shell & Routing", () => {
  it("renders workspace shell, loading state, and backend readiness data", async () => {
    const api = createMockApi();
    render(
      <AppRuntimeProvider api={api} config={testConfig}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    expect(screen.getByText("VoiceGuard")).toBeInTheDocument();
    expect(screen.getByRole("status")).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    });
    expect(screen.getByText("Ready")).toBeInTheDocument();
    expect(screen.getByText("v1.0.0")).toBeInTheDocument();
    expect(screen.getByText("async")).toBeInTheDocument();
    expect(screen.getByText("/api/v1/calls/{external_call_id}/audit")).toBeInTheDocument();
  });

  it("renders structured ErrorState when API probe fails and retries on click", async () => {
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
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppRuntimeProvider>
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/API probe failed \(NETWORK\)/);

    await user.click(screen.getByRole("button", { name: /Retry request/i }));

    await waitFor(() => {
      expect(screen.getByText("VoiceGuard v0.1.0")).toBeInTheDocument();
    });
    expect(getHealth).toHaveBeenCalledTimes(2);
  });

  it("navigates across M4.2 and M4.3 foundation routes cleanly", async () => {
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
      screen.getByRole("heading", { name: "Worker & Queue Monitoring" })
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Worker & Queue Monitoring is scoped to M4.3/i)
    ).toBeInTheDocument();
  });

  it("renders standalone LoadingState and EmptyState primitives", () => {
    render(
      <div>
        <LoadingState label="Syncing policies…" />
        <EmptyState title="No findings" message="No policy violations recorded." />
      </div>
    );
    expect(screen.getByRole("status")).toHaveTextContent("Syncing policies…");
    expect(screen.getByText("No findings")).toBeInTheDocument();
    expect(screen.getByText("No policy violations recorded.")).toBeInTheDocument();
  });
});
