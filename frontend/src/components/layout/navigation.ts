import type { LucideIcon } from "lucide-react";
import {
  Activity,
  FileSearch,
  LayoutDashboard,
  Server,
  ShieldCheck,
} from "lucide-react";

export interface NavItem {
  readonly path: string;
  readonly label: string;
  readonly section: string;
  readonly icon: LucideIcon;
  readonly group: "primary" | "secondary";
}

export const PRIMARY_NAV_ITEMS: readonly NavItem[] = [
  {
    path: "/",
    label: "Overview",
    section: "Safety Overview",
    icon: LayoutDashboard,
    group: "primary",
  },
  {
    path: "/audit",
    label: "Call Audit",
    section: "Audit Trail",
    icon: FileSearch,
    group: "primary",
  },
  {
    path: "/policies",
    label: "Policies",
    section: "Governance",
    icon: ShieldCheck,
    group: "primary",
  },
  {
    path: "/monitoring",
    label: "Workers & Queue",
    section: "Operations",
    icon: Activity,
    group: "primary",
  },
] as const;

export const SECONDARY_NAV_ITEMS: readonly NavItem[] = [
  {
    path: "/system",
    label: "System Status",
    section: "Diagnostics",
    icon: Server,
    group: "secondary",
  },
] as const;

export const NAV_ITEMS: readonly NavItem[] = [
  ...PRIMARY_NAV_ITEMS,
  ...SECONDARY_NAV_ITEMS,
] as const;

export function findNavItem(pathname: string): NavItem {
  if (pathname === "/dashboard") {
    return PRIMARY_NAV_ITEMS[0]!;
  }
  if (pathname.startsWith("/audit/")) {
    return PRIMARY_NAV_ITEMS[1]!;
  }
  return NAV_ITEMS.find((item) => item.path === pathname) ?? PRIMARY_NAV_ITEMS[0]!;
}
