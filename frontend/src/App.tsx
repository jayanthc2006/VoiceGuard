import { Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { CallAuditDetailPage } from "./pages/CallAuditDetailPage";
import { CallAuditExplorerPage } from "./pages/CallAuditExplorerPage";
import { DashboardPage } from "./pages/DashboardPage";
import { MilestoneScopePage } from "./pages/MilestoneScopePage";
import { PoliciesPage } from "./pages/PoliciesPage";
import { WorkspaceOverviewPage } from "./pages/WorkspaceOverviewPage";

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<WorkspaceOverviewPage />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/audit" element={<CallAuditExplorerPage />} />
        <Route path="/audit/:externalCallId" element={<CallAuditDetailPage />} />
        <Route path="/policies" element={<PoliciesPage />} />
        <Route
          path="/monitoring"
          element={
            <MilestoneScopePage
              title="Worker & Queue Monitoring"
              description="Monitor async worker availability, retry recovery, and dead-letter queue status."
              milestone="M4.3"
              endpoints={[
                "GET /ready",
                "GET /api/v1/metrics",
                "POST /api/v1/events/retry-failed",
              ]}
            />
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
