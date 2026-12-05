import { useCallback, useEffect, useRef, useState } from "react";
import { Menu, Shield, X } from "lucide-react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { formatEnvironmentBadge } from "../../config/env";
import { useAppRuntime } from "../../context/runtimeContext";
import {
  findNavItem,
  PRIMARY_NAV_ITEMS,
  SECONDARY_NAV_ITEMS,
} from "./navigation";

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function AppShell() {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const location = useLocation();
  const { config } = useAppRuntime();
  const activeNav = findNavItem(location.pathname);

  const sidebarRef = useRef<HTMLElement | null>(null);
  const menuBtnRef = useRef<HTMLButtonElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const wasOpenRef = useRef(false);

  const closeDrawer = useCallback(() => {
    setDrawerOpen(false);
  }, []);

  useEffect(() => {
    if (drawerOpen) {
      wasOpenRef.current = true;
      // Move focus into the open drawer (prefer visible close button, fallback to first focusable).
      const target =
        closeBtnRef.current ??
        sidebarRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ??
        null;
      target?.focus();
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false;
      menuBtnRef.current?.focus();
    }
  }, [drawerOpen]);

  useEffect(() => {
    if (!drawerOpen) {
      return undefined;
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeDrawer();
        return;
      }

      if (e.key === "Tab" && sidebarRef.current) {
        const focusables = Array.from(
          sidebarRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
        ).filter((el) => el.getClientRects().length > 0 || el === closeBtnRef.current);

        if (focusables.length === 0) {
          return;
        }
        const first = focusables[0]!;
        const last = focusables[focusables.length - 1]!;
        const active = document.activeElement as HTMLElement | null;

        if (e.shiftKey) {
          if (!active || active === first || !sidebarRef.current.contains(active)) {
            e.preventDefault();
            last.focus();
          }
        } else if (!active || active === last || !sidebarRef.current.contains(active)) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen, closeDrawer]);

  const isDashboardActive =
    location.pathname === "/" || location.pathname === "/dashboard";

  return (
    <div className="vg-shell">
      <div
        className={`vg-backdrop ${drawerOpen ? "vg-backdrop--open" : ""}`}
        onClick={closeDrawer}
        aria-hidden="true"
      />

      <aside
        id="vg-primary-nav-drawer"
        ref={sidebarRef}
        className={`vg-sidebar ${drawerOpen ? "vg-sidebar--open" : ""}`}
        role={drawerOpen ? "dialog" : undefined}
        aria-modal={drawerOpen ? true : undefined}
        aria-label="Primary navigation"
      >
        <div className="vg-sidebar-brand">
          <div className="vg-sidebar-brand-identity">
            <span className="vg-brand-mark" aria-hidden="true">
              <Shield size={16} />
            </span>
            <div>
              <div className="vg-brand-title">VoiceGuard</div>
              <div className="vg-brand-subtitle">Safety &amp; Audit Console</div>
            </div>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            className="vg-drawer-close-btn"
            onClick={closeDrawer}
            aria-label="Close navigation menu"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <nav className="vg-nav" aria-label="Console sections">
          <div className="vg-nav-section-label">Console</div>
          {PRIMARY_NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.path}
                to={item.path}
                end={item.path === "/"}
                className={({ isActive }) =>
                  `vg-nav-link ${
                    isActive || (item.path === "/" && isDashboardActive)
                      ? "vg-nav-link--active"
                      : ""
                  }`
                }
                onClick={closeDrawer}
              >
                <span className="vg-nav-link-left">
                  <Icon size={16} aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
              </NavLink>
            );
          })}

          <div className="vg-nav-spacer" />

          <div className="vg-nav-section-label">System</div>
          {SECONDARY_NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.path}
                to={item.path}
                className={({ isActive }) =>
                  `vg-nav-link ${isActive ? "vg-nav-link--active" : ""}`
                }
                onClick={closeDrawer}
              >
                <span className="vg-nav-link-left">
                  <Icon size={16} aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
              </NavLink>
            );
          })}
        </nav>
      </aside>

      <div className="vg-main-col">
        <header className="vg-header">
          <div className="vg-header-left">
            <button
              ref={menuBtnRef}
              type="button"
              className="vg-menu-btn"
              onClick={() => setDrawerOpen((prev) => !prev)}
              aria-label="Open navigation menu"
              aria-expanded={drawerOpen}
              aria-controls="vg-primary-nav-drawer"
            >
              <Menu size={18} aria-hidden="true" />
            </button>
            <span className="vg-header-section">{activeNav.section}</span>
          </div>

          <div className="vg-header-right">
            <span
              className={`vg-env-chip vg-env-chip--${config.appEnv}`}
              title={`Runtime environment: ${config.appEnv}`}
            >
              {formatEnvironmentBadge(config.appEnv)}
            </span>
          </div>
        </header>

        <main className="vg-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
