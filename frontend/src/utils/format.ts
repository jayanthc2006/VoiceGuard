/** Formatting helpers for timestamps, numeric counts, and ratios. */

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toISOString().replace("T", " ").replace(/\.\d{3}Z$/, " UTC");
}

export function formatCount(value: number): string {
  return value.toLocaleString("en-US");
}

export function formatMs(value: number): string {
  return `${value.toFixed(2)} ms`;
}

export function formatRate(value: number): string {
  if (!Number.isFinite(value) || value < 0) {
    return "N/A";
  }
  if (value > 0 && value < 0.01) {
    return "<0.01 ev/s";
  }
  return `${value.toFixed(2)} ev/s`;
}

export interface FormattedThroughput {
  readonly primary: string;
  readonly secondary: string;
  readonly isIdle: boolean;
}

/**
 * Format point-in-time evaluation throughput without hiding small positive rates
 * (e.g. 0.0005 ev/s -> "<0.01 ev/s") and distinguishing idle vs active-processing states.
 */
export function formatEvaluationThroughput(
  throughputEventsPerSec: number,
  processingEvents: number,
  activeWorkers: number
): FormattedThroughput {
  const safeWorkers =
    Number.isFinite(activeWorkers) && activeWorkers >= 0
      ? Math.trunc(activeWorkers)
      : 0;
  const safeProcessing =
    Number.isFinite(processingEvents) && processingEvents >= 0
      ? Math.trunc(processingEvents)
      : 0;
  const workerText = `${formatCount(safeWorkers)} active ${
    safeWorkers === 1 ? "worker" : "workers"
  }`;

  if (!Number.isFinite(throughputEventsPerSec) || throughputEventsPerSec < 0) {
    return {
      primary: "N/A",
      secondary: workerText,
      isIdle: false,
    };
  }

  if (throughputEventsPerSec === 0) {
    if (safeProcessing === 0) {
      return {
        primary: `Idle · ${workerText}`,
        secondary: "No evaluations currently in flight",
        isIdle: true,
      };
    }
    return {
      primary: "0.00 ev/s",
      secondary: `${formatCount(safeProcessing)} processing · ${workerText}`,
      isIdle: false,
    };
  }

  if (throughputEventsPerSec < 0.01) {
    return {
      primary: "<0.01 ev/s",
      secondary:
        safeProcessing > 0
          ? `${formatCount(safeProcessing)} processing · ${workerText}`
          : workerText,
      isIdle: false,
    };
  }

  return {
    primary: `${throughputEventsPerSec.toFixed(2)} ev/s`,
    secondary:
      safeProcessing > 0
        ? `${formatCount(safeProcessing)} processing · ${workerText}`
        : workerText,
    isIdle: false,
  };
}

export function formatPercent(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "N/A";
  }
  return `${(value * 100).toFixed(1)}%`;
}

/**
 * Format a part-of-whole share percentage without rounding small nonzero counts to 0.0%.
 * E.g. 50 / 146,523 -> "0.03%", 1 / 146,523 -> "<0.01%", 0 / 100 -> "0.0%".
 */
export function formatSharePercent(count: number, total: number): string {
  if (total <= 0 || count <= 0) {
    return "0.0%";
  }
  const pct = Math.min(100, (count / total) * 100);
  if (pct < 0.01) {
    return "<0.01%";
  }
  if (pct < 0.1) {
    return `${pct.toFixed(2)}%`;
  }
  return `${pct.toFixed(1)}%`;
}

/**
 * Format a share percentage with consistent fixed decimal places (default 2)
 * so lifecycle rows (e.g. 99.97% + 0.03% + 0.00%) remain mutually consistent.
 */
export function formatFixedSharePercent(
  count: number,
  total: number,
  decimals = 2
): string {
  if (total <= 0 || count <= 0 || !Number.isFinite(count) || !Number.isFinite(total)) {
    return `${(0).toFixed(decimals)}%`;
  }
  const pct = Math.min(100, (count / total) * 100);
  return `${pct.toFixed(decimals)}%`;
}
