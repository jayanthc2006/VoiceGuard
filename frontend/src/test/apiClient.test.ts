import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/errors";
import { HttpClient } from "../api/httpClient";
import { createVoiceGuardApi } from "../api/voiceguardApi";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("VoiceGuard API client", () => {
  it("handles successful GET /health and GET /ready responses", async () => {
    const mockFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ status: "ok", service: "VoiceGuard", version: "0.1.0" })
      )
      .mockResolvedValueOnce(
        jsonResponse({
          status: "ready",
          database_ready: true,
          critical_policy_ready: true,
          active_policy_version: "v1.0.0",
          audit_mode: "async",
          worker_ready: true,
          active_workers: 2,
        })
      );

    const api = createVoiceGuardApi(
      new HttpClient({
        baseUrl: "http://127.0.0.1:8000",
        timeoutMs: 5_000,
        fetchImpl: mockFetch,
      })
    );

    const health = await api.getHealth();
    expect(health).toEqual({
      status: "ok",
      service: "VoiceGuard",
      version: "0.1.0",
    });

    const readiness = await api.getReady();
    expect(readiness.httpStatus).toBe(200);
    expect(readiness.isReady).toBe(true);
    expect(readiness.payload.active_workers).toBe(2);
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("returns structured ReadinessResult when GET /ready responds HTTP 503 degraded", async () => {
    const mockFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonResponse(
        {
          status: "degraded",
          database_ready: true,
          critical_policy_ready: true,
          active_policy_version: "v1.0.0",
          audit_mode: "async",
          worker_ready: false,
          active_workers: 0,
        },
        503
      )
    );

    const api = createVoiceGuardApi(
      new HttpClient({
        baseUrl: "http://127.0.0.1:8000",
        timeoutMs: 5_000,
        fetchImpl: mockFetch,
      })
    );

    const readiness = await api.getReady();
    expect(readiness.httpStatus).toBe(503);
    expect(readiness.isReady).toBe(false);
    expect(readiness.payload.status).toBe("degraded");
  });

  it("extracts FastAPI 409 detail and 422 validation errors into ApiError", async () => {
    const mockFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          { detail: "idempotency_key 'k-1' was already used with a different payload" },
          409
        )
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            detail: [
              {
                loc: ["body", "occurred_at"],
                msg: "occurred_at must include an explicit timezone offset",
              },
            ],
          },
          422
        )
      );

    const api = createVoiceGuardApi(
      new HttpClient({
        baseUrl: "http://127.0.0.1:8000",
        timeoutMs: 5_000,
        fetchImpl: mockFetch,
      })
    );

    const samplePayload = {
      external_call_id: "call-1",
      agent_id: "agent-1",
      idempotency_key: "k-1",
      sequence_number: 0,
      event_type: "user_utterance" as const,
      actor: "user" as const,
      occurred_at: "2026-12-05T00:00:00Z",
      payload: { text: "hello" },
    };

    await expect(api.ingestEvent(samplePayload)).rejects.toMatchObject({
      name: "ApiError",
      kind: "HTTP",
      status: 409,
      detail: "idempotency_key 'k-1' was already used with a different payload",
    });

    await expect(api.ingestEvent(samplePayload)).rejects.toMatchObject({
      name: "ApiError",
      kind: "VALIDATION",
      status: 422,
      detail:
        "body.occurred_at: occurred_at must include an explicit timezone offset",
    });
  });

  it("encodes call IDs and query parameters and handles network / abort errors", async () => {
    const mockFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ recovered_events: 3 }))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));

    const api = createVoiceGuardApi(
      new HttpClient({
        baseUrl: "http://127.0.0.1:8000",
        timeoutMs: 5_000,
        fetchImpl: mockFetch,
      })
    );

    const retry = await api.retryFailedEvents(25);
    expect(retry.recovered_events).toBe(3);
    expect(mockFetch.mock.calls[0]?.[0]).toBe(
      "http://127.0.0.1:8000/api/v1/events/retry-failed?limit=25"
    );

    await expect(api.getCallAudit("call/with space")).rejects.toSatisfy(
      (err: unknown) =>
        err instanceof ApiError && err.kind === "NETWORK" && err.isRetryable
    );
    expect(mockFetch.mock.calls[1]?.[0]).toBe(
      "http://127.0.0.1:8000/api/v1/calls/call%2Fwith%20space/audit"
    );

    const controller = new AbortController();
    controller.abort();
    await expect(api.getHealth(controller.signal)).rejects.toMatchObject({
      kind: "ABORTED",
    });
  });
});
