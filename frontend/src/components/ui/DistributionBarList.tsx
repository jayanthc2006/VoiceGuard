import type { BadgeTone } from "./StatusBadge";
import {
  formatCount,
  formatFixedSharePercent,
  formatSharePercent,
} from "../../utils/format";

export interface DistributionSegment {
  readonly label: string;
  readonly count: number;
  readonly tone: BadgeTone;
}

export interface DistributionBarListProps {
  segments: readonly DistributionSegment[];
  total: number;
  emptyLabel?: string;
  unitSingular?: string;
  unitPlural?: string;
  fixedPercentDecimals?: number;
}

export function DistributionBarList({
  segments,
  total,
  emptyLabel = "No recorded items yet.",
  unitSingular,
  unitPlural,
  fixedPercentDecimals,
}: DistributionBarListProps) {
  if (total <= 0) {
    return <p className="vg-inline-note">{emptyLabel}</p>;
  }

  return (
    <div className="vg-bar-list">
      {segments.map((seg) => {
        const pct = total > 0 ? Math.min(100, (seg.count / total) * 100) : 0;
        const pctText =
          fixedPercentDecimals !== undefined
            ? formatFixedSharePercent(seg.count, total, fixedPercentDecimals)
            : formatSharePercent(seg.count, total);
        const unitLabel =
          unitSingular && unitPlural
            ? ` ${seg.count === 1 ? unitSingular : unitPlural}`
            : "";
        return (
          <div className="vg-bar-row" key={seg.label}>
            <div className="vg-bar-meta">
              <span className="vg-bar-label">{seg.label}</span>
              <span className="vg-mono vg-bar-count">
                {formatCount(seg.count)}
                {unitLabel} ({pctText})
              </span>
            </div>
            <div
              className="vg-bar-track"
              role="progressbar"
              aria-label={seg.label}
              aria-valuenow={seg.count}
              aria-valuemin={0}
              aria-valuemax={total}
            >
              <div
                className={`vg-bar-fill vg-bar-fill--${seg.tone}`}
                style={{
                  width: `${pct}%`,
                  minWidth: seg.count > 0 ? "3px" : undefined,
                }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}
