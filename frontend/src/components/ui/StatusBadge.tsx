import type { ReactNode } from "react";

export type BadgeTone = "success" | "warning" | "danger" | "neutral" | "info";

export interface StatusBadgeProps {
  tone: BadgeTone;
  children: ReactNode;
  showDot?: boolean;
}

export function StatusBadge({
  tone,
  children,
  showDot = false,
}: StatusBadgeProps) {
  return (
    <span className={`vg-badge vg-badge--${tone}`}>
      {showDot && <span className="vg-badge-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}
