import type { LucideIcon } from "lucide-react";
import {
  Activity,
  FileSearch,
  LayoutDashboard,
  ShieldCheck,
  Terminal,
} from "lucide-react";

export interface NavItem {
  readonly path: string;
  readonly label: string;
  readonly pageTitle: string;
  readonly icon: LucideIcon;
  readonly milestone: "M4.1" | "M4.2" | "M4.3";
  readonly description: string;
}

export const NAV_ITEMS: readonly NavItem[] = [
  {
    path: "/",
    label: "Workspace",
    pageTitle: "Workspace & API Foundation",
    icon: Terminal,
    milestone: "M4.1",
    description:
      "Backend connectivity, readiness verification, and typed FastAPI contract status.",
  },
  {
    path: "/dashboard",
    label: "Safety Dashboard",
    pageTitle: "Safety & Throughput Dashboard",
    icon: LayoutDashboard,
    milestone: "M4.2",
    description:
      "Live safety KPIs, decision distributions, and queue telemetry (scheduled for M4.2).",
  },
  {
    path: "/audit",
    label: "Call Audit",
    pageTitle: "Call Audit Explorer",
    icon: FileSearch,
    milestone: "M4.2",
    description:
      "Ordered call event timeline, policy findings, and gap reconciliation (scheduled for M4.2).",
  },
  {
    path: "/policies",
    label: "Policies",
    pageTitle: "Safety Policy Registry",
    icon: ShieldCheck,
    milestone: "M4.2",
    description:
      "Registered policy versions, SHA-256 digests, and ad-hoc evaluator (scheduled for M4.2).",
  },
  {
    path: "/monitoring",
    label: "Workers & Queue",
    pageTitle: "Worker & Queue Monitoring",
    icon: Activity,
    milestone: "M4.3",
    description:
      "Async worker health, retry/DLQ inspection, and UI acceptance checks (scheduled for M4.3).",
  },
] as const;

export function findNavItem(pathname: string): NavItem {
  if (pathname.startsWith("/audit/")) {
    return NAV_ITEMS.find((item) => item.path === "/audit") ?? NAV_ITEMS[0]!;
  }
  return (
    NAV_ITEMS.find((item) => item.path === pathname) ?? NAV_ITEMS[0]!
  );
}
