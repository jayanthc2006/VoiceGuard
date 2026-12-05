/**
 * Centralized, typed VoiceGuard API client covering all 11 real FastAPI endpoints.
 * No invented endpoints or fabricated payloads.
 */

import { appConfig } from "../config/env";
import type {
  CallAuditResponse,
  CallListParams,
  CallListResponse,
  EventIngestRequest,
  EventIngestResponse,
  HealthResponse,
  ObservabilityMetricsResponse,
  PolicyEvaluateRequest,
  PolicyEvaluateResponse,
  PolicyVersionOut,
  ReadinessResponse,
  ReconcileResponse,
  RetryFailedEventsResponse,
  WorkerListResponse,
} from "../types/api";
import { HttpClient, type HttpResponse } from "./httpClient";

export interface ReadinessResult {
  httpStatus: number;
  isReady: boolean;
  payload: ReadinessResponse;
}

export interface VoiceGuardApiClient {
  getHealth(signal?: AbortSignal): Promise<HealthResponse>;
  getReady(signal?: AbortSignal): Promise<ReadinessResult>;
  getMetrics(signal?: AbortSignal): Promise<ObservabilityMetricsResponse>;
  listWorkers(signal?: AbortSignal): Promise<WorkerListResponse>;
  ingestEvent(
    request: EventIngestRequest,
    signal?: AbortSignal
  ): Promise<HttpResponse<EventIngestResponse>>;
  listCalls(
    params?: CallListParams,
    signal?: AbortSignal
  ): Promise<CallListResponse>;
  getCallAudit(
    externalCallId: string,
    signal?: AbortSignal
  ): Promise<CallAuditResponse>;
  reconcileCallGap(
    externalCallId: string,
    signal?: AbortSignal
  ): Promise<ReconcileResponse>;
  retryFailedEvents(
    limit?: number,
    signal?: AbortSignal
  ): Promise<RetryFailedEventsResponse>;
  listPolicyVersions(signal?: AbortSignal): Promise<PolicyVersionOut[]>;
  evaluatePolicy(
    request: PolicyEvaluateRequest,
    signal?: AbortSignal
  ): Promise<PolicyEvaluateResponse>;
}

export function createVoiceGuardApi(http: HttpClient): VoiceGuardApiClient {
  return {
    async getHealth(signal?: AbortSignal): Promise<HealthResponse> {
      const res = await http.request<HealthResponse>("/health", { signal });
      return res.data;
    },

    async getReady(signal?: AbortSignal): Promise<ReadinessResult> {
      const res = await http.request<ReadinessResponse>("/ready", {
        signal,
        acceptedStatuses: [503],
      });
      return {
        httpStatus: res.status,
        isReady: res.ok && res.data.status === "ready",
        payload: res.data,
      };
    },

    async getMetrics(
      signal?: AbortSignal
    ): Promise<ObservabilityMetricsResponse> {
      const res = await http.request<ObservabilityMetricsResponse>(
        "/api/v1/metrics",
        { signal }
      );
      return res.data;
    },

    async listWorkers(signal?: AbortSignal): Promise<WorkerListResponse> {
      const res = await http.request<WorkerListResponse>("/api/v1/workers", {
        signal,
      });
      return res.data;
    },

    async ingestEvent(
      request: EventIngestRequest,
      signal?: AbortSignal
    ): Promise<HttpResponse<EventIngestResponse>> {
      return http.request<EventIngestResponse>("/api/v1/events", {
        method: "POST",
        body: request,
        signal,
      });
    },

    async listCalls(
      params: CallListParams = {},
      signal?: AbortSignal
    ): Promise<CallListResponse> {
      const res = await http.request<CallListResponse>("/api/v1/calls", {
        signal,
        query: {
          page: params.page,
          page_size: params.page_size,
          search: params.search?.trim() ? params.search.trim() : undefined,
          status: params.status,
          decision: params.decision,
        },
      });
      return res.data;
    },

    async getCallAudit(
      externalCallId: string,
      signal?: AbortSignal
    ): Promise<CallAuditResponse> {
      const encodedId = encodeURIComponent(externalCallId);
      const res = await http.request<CallAuditResponse>(
        `/api/v1/calls/${encodedId}/audit`,
        { signal }
      );
      return res.data;
    },

    async reconcileCallGap(
      externalCallId: string,
      signal?: AbortSignal
    ): Promise<ReconcileResponse> {
      const encodedId = encodeURIComponent(externalCallId);
      const res = await http.request<ReconcileResponse>(
        `/api/v1/calls/${encodedId}/reconcile`,
        { method: "POST", signal }
      );
      return res.data;
    },

    async retryFailedEvents(
      limit = 100,
      signal?: AbortSignal
    ): Promise<RetryFailedEventsResponse> {
      const res = await http.request<RetryFailedEventsResponse>(
        "/api/v1/events/retry-failed",
        {
          method: "POST",
          query: { limit },
          signal,
        }
      );
      return res.data;
    },

    async listPolicyVersions(signal?: AbortSignal): Promise<PolicyVersionOut[]> {
      const res = await http.request<PolicyVersionOut[]>(
        "/api/v1/policies/versions",
        { signal }
      );
      return res.data;
    },

    async evaluatePolicy(
      request: PolicyEvaluateRequest,
      signal?: AbortSignal
    ): Promise<PolicyEvaluateResponse> {
      const res = await http.request<PolicyEvaluateResponse>(
        "/api/v1/policies/evaluate",
        { method: "POST", body: request, signal }
      );
      return res.data;
    },
  };
}

export interface ApiEndpointDescriptor {
  readonly method: "GET" | "POST";
  readonly path: string;
  readonly summary: string;
  readonly milestone: "M4.1" | "M4.2" | "M4.3";
}

export const INTEGRATED_API_ENDPOINTS: readonly ApiEndpointDescriptor[] = [
  { method: "GET", path: "/health", summary: "API process liveness", milestone: "M4.1" },
  {
    method: "GET",
    path: "/ready",
    summary: "Database, active critical policy, and worker readiness",
    milestone: "M4.1",
  },
  {
    method: "GET",
    path: "/api/v1/metrics",
    summary: "Throughput, latency percentiles, queue depth, and quality metrics",
    milestone: "M4.2",
  },
  {
    method: "GET",
    path: "/api/v1/workers",
    summary: "Per-worker heartbeat liveness, age, and staleness status",
    milestone: "M4.3",
  },
  {
    method: "GET",
    path: "/api/v1/calls",
    summary: "Paginated, searchable, filterable call-session list",
    milestone: "M4.2",
  },
  {
    method: "GET",
    path: "/api/v1/calls/{external_call_id}/audit",
    summary: "Single-snapshot call audit timeline and findings",
    milestone: "M4.2",
  },
  {
    method: "POST",
    path: "/api/v1/calls/{external_call_id}/reconcile",
    summary: "Abandoned sequence-gap reconciliation",
    milestone: "M4.2",
  },
  {
    method: "POST",
    path: "/api/v1/events",
    summary: "Idempotent voice event ingestion",
    milestone: "M4.2",
  },
  {
    method: "POST",
    path: "/api/v1/events/retry-failed",
    summary: "Bounded recovery trigger for failed events",
    milestone: "M4.3",
  },
  {
    method: "GET",
    path: "/api/v1/policies/versions",
    summary: "Registered safety policy versions and SHA-256 digests",
    milestone: "M4.2",
  },
  {
    method: "POST",
    path: "/api/v1/policies/evaluate",
    summary: "Stateless ad-hoc policy evaluation",
    milestone: "M4.2",
  },
] as const;

export const defaultHttpClient = new HttpClient({
  baseUrl: appConfig.apiBaseUrl,
  timeoutMs: appConfig.apiTimeoutMs,
});

export const voiceguardApi: VoiceGuardApiClient =
  createVoiceGuardApi(defaultHttpClient);
