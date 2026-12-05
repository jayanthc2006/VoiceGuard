import { useState } from "react";
import { Menu, Shield, X } from "lucide-react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAppRuntime } from "../../context/runtimeContext";
import { StatusBadge } from "../ui/StatusBadge";
import { findNavItem, NAV_ITEMS } from "./navigation";

export function AppShell() {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const location = useLocation();
  const { config } = useAppRuntime();
  const activeNav = findNavItem(location.pathname);

  const envTone =
    config.appEnv === "production"
      ? "danger"
      : config.appEnv === "staging"
        ? "warning"
        : "info";

  return (
    <div className="vg-shell">
      <div
        className={`vg-backdrop ${drawerOpen ? "vg-backdrop--open" : ""}`}
        onClick={() => setDrawerOpen(false)}
        aria-hidden="true"
      />

      <aside
        className={`vg-sidebar ${drawerOpen ? "vg-sidebar--open" : ""}`}
        aria-label="Primary navigation"
      >
        <div className="vg-sidebar-brand">
          <span className="vg-brand-mark" aria-hidden="true">
            <Shield size={16} />
          </span>
          <div>
            <div className="vg-brand-title">VoiceGuard</div>
            <div className="vg-brand-subtitle">Safety &amp; Audit Console</div>
          </div>
        </div>

        <nav className="vg-nav">
          <div className="vg-nav-section-label">Platform</div>
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.path}
                to={item.path}
                end={item.path === "/"}
                className="vg-nav-link"
                onClick={() => setDrawerOpen(false)}
              >
                <span className="vg-nav-link-left">
                  <Icon size={16} aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
                <span className="vg-nav-pill">{item.milestone}</span>
              </NavLink>
            );
          })}
        </nav>

        <div className="vg-sidebar-footer">
          <span>Iteration: M4.1 Foundation</span>
          <span className="vg-mono">
            API: {config.apiBaseUrl || "same-origin"}
          </span>
        </div>
      </aside>

      <div className="vg-main-col">
        <header className="vg-header">
          <div className="vg-header-left">
            <button
              type="button"
              className="vg-menu-btn"
              onClick={() => setDrawerOpen((prev) => !prev)}
              aria-label={drawerOpen ? "Close navigation menu" : "Open navigation menu"}
              aria-expanded={drawerOpen}
            >
              {drawerOpen ? <X size={18} /> : <Menu size={18} />}
            </button>
            <span className="vg-header-crumb">{activeNav.pageTitle}</span>
          </div>

          <div className="vg-header-right">
            <StatusBadge tone={envTone}>{config.appEnv.toUpperCase()}</StatusBadge>
            <StatusBadge tone="neutral">M4.1</StatusBadge>
          </div>
        </header>

        <main className="vg-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
