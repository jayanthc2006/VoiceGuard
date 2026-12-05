import { Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { MilestoneScopePage } from "./pages/MilestoneScopePage";
import { WorkspaceOverviewPage } from "./pages/WorkspaceOverviewPage";

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<WorkspaceOverviewPage />} />
        <Route
          path="/dashboard"
          element={
            <MilestoneScopePage
              title="Safety & Throughput Dashboard"
              description="Operational throughput, latency percentiles, decision breakdowns, and queue health."
              milestone="M4.2"
              endpoints={["GET /api/v1/metrics", "GET /ready"]}
            />
          }
        />
        <Route
          path="/audit"
          element={
            <MilestoneScopePage
              title="Call Audit Explorer"
              description="Inspect single-snapshot call timelines, policy findings, and abandoned-gap reconciliation."
              milestone="M4.2"
              endpoints={[
                "GET /api/v1/calls/{external_call_id}/audit",
                "POST /api/v1/calls/{external_call_id}/reconcile",
              ]}
            />
          }
        />
        <Route
          path="/policies"
          element={
            <MilestoneScopePage
              title="Safety Policy Registry"
              description="Review versioned policy definitions, SHA-256 digests, and run stateless policy evaluations."
              milestone="M4.2"
              endpoints={[
                "GET /api/v1/policies/versions",
                "POST /api/v1/policies/evaluate",
              ]}
            />
          }
        />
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
