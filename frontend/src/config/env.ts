/** Centralized, validated frontend runtime configuration. */

export type AppEnvironment =
  | "development"
  | "demo"
  | "staging"
  | "production"
  | "test";

export function formatEnvironmentBadge(appEnv: AppEnvironment): string {
  switch (appEnv) {
    case "demo":
      return "EVALUATOR DEMO";
    case "staging":
      return "STAGING";
    case "production":
      return "PRODUCTION";
    case "test":
      return "TEST";
    case "development":
    default:
      return "DEVELOPMENT";
  }
}

export interface FrontendConfig {
  /** Normalized API base URL without trailing slash. Empty string means same-origin. */
  readonly apiBaseUrl: string;
  readonly appEnv: AppEnvironment;
  readonly apiTimeoutMs: number;
}

const DEFAULT_API_TIMEOUT_MS = 10_000;
const MIN_API_TIMEOUT_MS = 1_000;
const MAX_API_TIMEOUT_MS = 60_000;

function normalizeBaseUrl(raw: string | undefined): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return "";
  }
  if (!/^https?:\/\/[^/\s]+/i.test(trimmed)) {
    throw new Error(
      `Invalid VITE_API_BASE_URL "${trimmed}": expected an http(s):// origin or empty string for same-origin.`
    );
  }
  return trimmed.replace(/\/+$/, "");
}

function normalizeAppEnv(raw: string | undefined): AppEnvironment {
  const value = (raw ?? "development").trim().toLowerCase();
  if (
    value === "development" ||
    value === "demo" ||
    value === "staging" ||
    value === "production" ||
    value === "test"
  ) {
    return value;
  }
  return "development";
}

function normalizeTimeoutMs(raw: string | undefined): number {
  if (!raw || !raw.trim()) {
    return DEFAULT_API_TIMEOUT_MS;
  }
  const parsed = Number(raw);
  if (
    !Number.isFinite(parsed) ||
    parsed < MIN_API_TIMEOUT_MS ||
    parsed > MAX_API_TIMEOUT_MS
  ) {
    throw new Error(
      `Invalid VITE_API_TIMEOUT_MS "${raw}": must be a number between ${MIN_API_TIMEOUT_MS} and ${MAX_API_TIMEOUT_MS}.`
    );
  }
  return Math.round(parsed);
}

export function loadFrontendConfig(
  env: Record<string, string | undefined> = import.meta.env
): FrontendConfig {
  return Object.freeze({
    apiBaseUrl: normalizeBaseUrl(env.VITE_API_BASE_URL),
    appEnv: normalizeAppEnv(env.VITE_APP_ENV),
    apiTimeoutMs: normalizeTimeoutMs(env.VITE_API_TIMEOUT_MS),
  });
}

export const appConfig: FrontendConfig = loadFrontendConfig();
