/** Structured API error model aligned with FastAPI error responses. */

export type ApiErrorKind =
  | "NETWORK"
  | "TIMEOUT"
  | "ABORTED"
  | "HTTP"
  | "VALIDATION"
  | "PARSE";

export interface FastApiValidationItem {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly detail: string | null;
  readonly rawBody: unknown;
  readonly path: string;

  constructor(params: {
    message: string;
    kind: ApiErrorKind;
    path: string;
    status?: number | null;
    detail?: string | null;
    rawBody?: unknown;
    cause?: unknown;
  }) {
    super(params.message, params.cause !== undefined ? { cause: params.cause } : undefined);
    this.name = "ApiError";
    this.kind = params.kind;
    this.path = params.path;
    this.status = params.status ?? null;
    this.detail = params.detail ?? null;
    this.rawBody = params.rawBody ?? null;
  }

  get isAborted(): boolean {
    return this.kind === "ABORTED";
  }

  get isRetryable(): boolean {
    return (
      this.kind === "NETWORK" ||
      this.kind === "TIMEOUT" ||
      (this.status !== null && this.status >= 500)
    );
  }
}

export function extractFastApiDetail(body: unknown): string | null {
  if (!body || typeof body !== "object") {
    return typeof body === "string" && body.trim() ? body.trim() : null;
  }
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item: FastApiValidationItem) => {
        const loc = Array.isArray(item.loc) ? item.loc.join(".") : "";
        const msg = typeof item.msg === "string" ? item.msg : "";
        return loc && msg ? `${loc}: ${msg}` : msg || loc;
      })
      .filter(Boolean);
    if (parts.length > 0) {
      return parts.join("; ");
    }
  }
  return null;
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}
