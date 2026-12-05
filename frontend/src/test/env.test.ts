import { describe, expect, it } from "vitest";
import { formatEnvironmentBadge, loadFrontendConfig } from "../config/env";

describe("loadFrontendConfig", () => {
  it("uses safe defaults when env vars are omitted", () => {
    const cfg = loadFrontendConfig({});
    expect(cfg.apiBaseUrl).toBe("");
    expect(cfg.appEnv).toBe("development");
    expect(cfg.apiTimeoutMs).toBe(10_000);
  });

  it("strips trailing slashes from VITE_API_BASE_URL and parses timeout/env", () => {
    const cfg = loadFrontendConfig({
      VITE_API_BASE_URL: "http://127.0.0.1:8000///",
      VITE_APP_ENV: "staging",
      VITE_API_TIMEOUT_MS: "15000",
    });
    expect(cfg.apiBaseUrl).toBe("http://127.0.0.1:8000");
    expect(cfg.appEnv).toBe("staging");
    expect(cfg.apiTimeoutMs).toBe(15_000);
  });

  it("rejects malformed VITE_API_BASE_URL values", () => {
    expect(() =>
      loadFrontendConfig({ VITE_API_BASE_URL: "not-a-valid-url" })
    ).toThrow(/Invalid VITE_API_BASE_URL/);
  });

  it("rejects out-of-range VITE_API_TIMEOUT_MS values", () => {
    expect(() =>
      loadFrontendConfig({ VITE_API_TIMEOUT_MS: "50" })
    ).toThrow(/Invalid VITE_API_TIMEOUT_MS/);
    expect(() =>
      loadFrontendConfig({ VITE_API_TIMEOUT_MS: "999999" })
    ).toThrow(/Invalid VITE_API_TIMEOUT_MS/);
  });

  it("maps environment configurations to expected display badges and handles unknown/empty safely", () => {
    expect(formatEnvironmentBadge("development")).toBe("DEVELOPMENT");
    expect(formatEnvironmentBadge("demo")).toBe("EVALUATOR DEMO");
    expect(formatEnvironmentBadge("staging")).toBe("STAGING");
    expect(formatEnvironmentBadge("production")).toBe("PRODUCTION");

    expect(loadFrontendConfig({ VITE_APP_ENV: "demo" }).appEnv).toBe("demo");
    expect(loadFrontendConfig({ VITE_APP_ENV: "" }).appEnv).toBe("development");
    expect(loadFrontendConfig({ VITE_APP_ENV: "unexpected-env" }).appEnv).toBe(
      "development"
    );
  });
});
