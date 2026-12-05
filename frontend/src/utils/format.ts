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
  return `${value.toFixed(2)} ev/s`;
}

export function formatPercent(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "N/A";
  }
  return `${(value * 100).toFixed(1)}%`;
}
