import type { Decision, ProcessingStatus, Severity } from "../../types/api";
import { StatusBadge, type BadgeTone } from "./StatusBadge";

function decisionTone(decision: Decision | null): BadgeTone {
  if (decision === "DENY") return "danger";
  if (decision === "REVIEW") return "warning";
  if (decision === "ALLOW") return "success";
  return "neutral";
}

export function DecisionBadge({ decision }: { decision: Decision | null }) {
  return (
    <StatusBadge tone={decisionTone(decision)} showDot={decision !== null}>
      {decision ?? "UNDECIDED"}
    </StatusBadge>
  );
}

function processingStatusTone(status: ProcessingStatus): BadgeTone {
  switch (status) {
    case "EVALUATED":
      return "success";
    case "PENDING":
      return "info";
    case "PROCESSING":
      return "warning";
    case "FAILED":
    case "DEAD_LETTER":
      return "danger";
  }
}

export function ProcessingStatusBadge({ status }: { status: ProcessingStatus }) {
  return <StatusBadge tone={processingStatusTone(status)}>{status}</StatusBadge>;
}

function severityTone(severity: Severity): BadgeTone {
  if (severity === "CRITICAL" || severity === "HIGH") return "danger";
  if (severity === "MEDIUM") return "warning";
  return "neutral";
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <StatusBadge tone={severityTone(severity)}>{severity}</StatusBadge>;
}
