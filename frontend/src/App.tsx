import { Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { CallAuditDetailPage } from "./pages/CallAuditDetailPage";
import { CallAuditExplorerPage } from "./pages/CallAuditExplorerPage";
import { DashboardPage } from "./pages/DashboardPage";
import { MonitoringPage } from "./pages/MonitoringPage";
import { PoliciesPage } from "./pages/PoliciesPage";
import { WorkspaceOverviewPage } from "./pages/WorkspaceOverviewPage";

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/audit" element={<CallAuditExplorerPage />} />
        <Route path="/audit/:externalCallId" element={<CallAuditDetailPage />} />
        <Route path="/policies" element={<PoliciesPage />} />
        <Route path="/monitoring" element={<MonitoringPage />} />
        <Route path="/system" element={<WorkspaceOverviewPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
