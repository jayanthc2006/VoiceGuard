import { describe, expect, it } from "vitest";
import {
  formatEvaluationThroughput,
  formatFixedSharePercent,
  formatRate,
  formatSharePercent,
} from "../utils/format";

describe("Evaluation throughput formatting", () => {
  it("formats zero throughput with zero processing as Idle with dynamic worker count", () => {
    const res = formatEvaluationThroughput(0, 0, 2);
    expect(res.primary).toBe("Idle · 2 active workers");
    expect(res.isIdle).toBe(true);

    const singular = formatEvaluationThroughput(0, 0, 1);
    expect(singular.primary).toBe("Idle · 1 active worker");
  });

  it("formats 0.0005 throughput as <0.01 ev/s and never 0.00 ev/s", () => {
    const res = formatEvaluationThroughput(0.0005, 0, 2);
    expect(res.primary).toBe("<0.01 ev/s");
    expect(res.primary).not.toBe("0.00 ev/s");
    expect(res.secondary).toBe("2 active workers");
    expect(res.isIdle).toBe(false);
    expect(formatRate(0.0005)).toBe("<0.01 ev/s");
  });

  it("formats any positive throughput below 0.01 as <0.01 ev/s", () => {
    expect(formatEvaluationThroughput(0.0099, 0, 2).primary).toBe("<0.01 ev/s");
    expect(formatEvaluationThroughput(0.00001, 1, 3).primary).toBe("<0.01 ev/s");
  });

  it("formats exactly 0.01 throughput with 2 decimal places", () => {
    const res = formatEvaluationThroughput(0.01, 0, 2);
    expect(res.primary).toBe("0.01 ev/s");
    expect(res.isIdle).toBe(false);
  });

  it("formats normal throughput values such as 12.45 with 2 decimal places", () => {
    const res = formatEvaluationThroughput(12.45, 0, 4);
    expect(res.primary).toBe("12.45 ev/s");
    expect(res.secondary).toBe("4 active workers");
  });

  it("preserves truthful 0.00 ev/s and shows processing count when processing events are present", () => {
    const res = formatEvaluationThroughput(0, 3, 2);
    expect(res.primary).toBe("0.00 ev/s");
    expect(res.secondary).toBe("3 processing · 2 active workers");
    expect(res.isIdle).toBe(false);
  });

  it("handles invalid or non-finite throughput values defensively", () => {
    expect(formatEvaluationThroughput(Number.NaN, 0, 2).primary).toBe("N/A");
    expect(formatEvaluationThroughput(Number.POSITIVE_INFINITY, 0, 2).primary).toBe(
      "N/A"
    );
    expect(formatEvaluationThroughput(-1, 0, 2).primary).toBe("N/A");
    expect(formatRate(Number.NaN)).toBe("N/A");
  });
});

describe("Small share percentage formatting", () => {
  it("preserves small nonzero shares without rounding to 0.0%", () => {
    expect(formatSharePercent(50, 146523)).toBe("0.03%");
    expect(formatSharePercent(1, 146523)).toBe("<0.01%");
    expect(formatSharePercent(0, 146523)).toBe("0.0%");
    expect(formatSharePercent(60, 100)).toBe("60.0%");
  });

  it("formats lifecycle percentages consistently to 2 decimal places and handles zero total", () => {
    expect(formatFixedSharePercent(146473, 146523, 2)).toBe("99.97%");
    expect(formatFixedSharePercent(50, 146523, 2)).toBe("0.03%");
    expect(formatFixedSharePercent(0, 146523, 2)).toBe("0.00%");
    expect(formatFixedSharePercent(0, 0, 2)).toBe("0.00%");
  });
});
