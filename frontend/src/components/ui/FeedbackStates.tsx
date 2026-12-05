import type { ReactNode } from "react";
import { AlertTriangle, Inbox, RefreshCw } from "lucide-react";

export interface LoadingStateProps {
  label?: string;
  detail?: string;
}

export function LoadingState({
  label = "Loading data…",
  detail,
}: LoadingStateProps) {
  return (
    <div className="vg-state-box" role="status" aria-live="polite">
      <span className="vg-spinner" aria-hidden="true" />
      <p className="vg-state-title">{label}</p>
      {detail && <p className="vg-state-message">{detail}</p>}
    </div>
  );
}

export interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}

export function ErrorState({
  title = "Unable to load data",
  message,
  onRetry,
  retryLabel = "Retry request",
}: ErrorStateProps) {
  return (
    <div className="vg-state-box vg-state-box--error" role="alert">
      <AlertTriangle size={20} color="#b91c1c" aria-hidden="true" />
      <p className="vg-state-title">{title}</p>
      <p className="vg-state-message">{message}</p>
      {onRetry && (
        <button type="button" className="vg-btn" onClick={onRetry}>
          <RefreshCw size={14} aria-hidden="true" />
          {retryLabel}
        </button>
      )}
    </div>
  );
}

export interface EmptyStateProps {
  title: string;
  message: string;
  action?: ReactNode;
}

export function EmptyState({ title, message, action }: EmptyStateProps) {
  return (
    <div className="vg-state-box">
      <Inbox size={20} color="#64748b" aria-hidden="true" />
      <p className="vg-state-title">{title}</p>
      <p className="vg-state-message">{message}</p>
      {action}
    </div>
  );
}
