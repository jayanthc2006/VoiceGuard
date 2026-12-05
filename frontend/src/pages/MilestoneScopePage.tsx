import { Link } from "react-router-dom";
import { Card } from "../components/ui/Card";
import { EmptyState } from "../components/ui/FeedbackStates";
import { PageContainer } from "../components/ui/PageContainer";
import { StatusBadge } from "../components/ui/StatusBadge";

export interface MilestoneScopePageProps {
  title: string;
  description: string;
  milestone: "M4.2" | "M4.3";
  endpoints: readonly string[];
}

export function MilestoneScopePage({
  title,
  description,
  milestone,
  endpoints,
}: MilestoneScopePageProps) {
  return (
    <PageContainer
      title={title}
      description={description}
      actions={<StatusBadge tone="info">Scheduled: {milestone}</StatusBadge>}
    >
      <Card>
        <EmptyState
          title={`${title} is scoped to ${milestone}`}
          message={`M4.1 establishes the application shell, routing, and typed API contracts (${endpoints.join(", ")}). Interactive views and charts will be implemented in ${milestone} without fabricated placeholder data.`}
          action={
            <Link to="/" className="vg-btn">
              Return to Workspace
            </Link>
          }
        />
      </Card>
    </PageContainer>
  );
}
