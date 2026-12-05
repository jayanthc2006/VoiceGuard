/** Reusable, typed fetch-based HTTP client with AbortSignal and timeout handling. */

import { ApiError, extractFastApiDetail } from "./errors";

export interface HttpClientOptions {
  baseUrl: string;
  timeoutMs: number;
  fetchImpl?: typeof fetch;
}

export interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined>;
  signal?: AbortSignal;
  timeoutMs?: number;
  /**
   * Optional HTTP error status codes whose JSON body should be returned
   * rather than throwing (e.g. GET /ready legitimately returns HTTP 503 with
   * a structured ReadinessResponse payload).
   */
  acceptedStatuses?: number[];
}

export interface HttpResponse<T> {
  status: number;
  ok: boolean;
  data: T;
}

export class HttpClient {
  private readonly baseUrl: string;
  private readonly defaultTimeoutMs: number;
  private readonly fetchImpl: typeof fetch;

  constructor(options: HttpClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.defaultTimeoutMs = options.timeoutMs;
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  }

  buildUrl(
    path: string,
    query?: Record<string, string | number | boolean | undefined>
  ): string {
    const normalizedPath = path.startsWith("/") ? path : `/${path}`;
    const base = `${this.baseUrl}${normalizedPath}`;
    if (!query) {
      return base;
    }
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined) {
        params.set(key, String(value));
      }
    }
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  }

  async request<T>(
    path: string,
    options: RequestOptions = {}
  ): Promise<HttpResponse<T>> {
    const method = options.method ?? "GET";
    const timeoutMs = options.timeoutMs ?? this.defaultTimeoutMs;
    const url = this.buildUrl(path, options.query);

    const controller = new AbortController();
    let timedOut = false;

    const onExternalAbort = () => controller.abort();
    if (options.signal) {
      if (options.signal.aborted) {
        throw new ApiError({
          kind: "ABORTED",
          path,
          message: `Request to ${path} was cancelled before dispatch.`,
        });
      }
      options.signal.addEventListener("abort", onExternalAbort, { once: true });
    }

    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);

    const headers: Record<string, string> = {
      Accept: "application/json",
    };
    let serializedBody: string | undefined;
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      serializedBody = JSON.stringify(options.body);
    }

    try {
      const response = await this.fetchImpl(url, {
        method,
        headers,
        body: serializedBody,
        signal: controller.signal,
      });

      const parsedBody = await this.parseResponseBody(response, path);
      const isAccepted =
        response.ok || (options.acceptedStatuses?.includes(response.status) ?? false);

      if (!isAccepted) {
        const detail = extractFastApiDetail(parsedBody);
        const kind = response.status === 422 ? "VALIDATION" : "HTTP";
        throw new ApiError({
          kind,
          path,
          status: response.status,
          detail,
          rawBody: parsedBody,
          message:
            detail ??
            `Request to ${path} failed with HTTP ${response.status} ${response.statusText}`.trim(),
        });
      }

      return {
        status: response.status,
        ok: response.ok,
        data: parsedBody as T,
      };
    } catch (error) {
      if (error instanceof ApiError) {
        throw error;
      }
      if (timedOut) {
        throw new ApiError({
          kind: "TIMEOUT",
          path,
          message: `Request to ${path} timed out after ${timeoutMs} ms.`,
          cause: error,
        });
      }
      if (
        (error instanceof DOMException && error.name === "AbortError") ||
        options.signal?.aborted
      ) {
        throw new ApiError({
          kind: "ABORTED",
          path,
          message: `Request to ${path} was cancelled.`,
          cause: error,
        });
      }
      throw new ApiError({
        kind: "NETWORK",
        path,
        message: `Unable to reach VoiceGuard API at ${url}.`,
        cause: error,
      });
    } finally {
      clearTimeout(timer);
      if (options.signal) {
        options.signal.removeEventListener("abort", onExternalAbort);
      }
    }
  }

  private async parseResponseBody(
    response: Response,
    path: string
  ): Promise<unknown> {
    const contentType = response.headers.get("content-type") ?? "";
    const text = await response.text();
    if (!text) {
      return null;
    }
    if (contentType.includes("application/json")) {
      try {
        return JSON.parse(text);
      } catch (error) {
        throw new ApiError({
          kind: "PARSE",
          path,
          status: response.status,
          message: `Invalid JSON response received from ${path}.`,
          rawBody: text,
          cause: error,
        });
      }
    }
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  }
}
