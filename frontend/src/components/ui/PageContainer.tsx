import type { ReactNode } from "react";

export interface PageContainerProps {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
}

export function PageContainer({
  title,
  description,
  actions,
  children,
}: PageContainerProps) {
  return (
    <div className="vg-page">
      <div className="vg-page-header">
        <div>
          <h1 className="vg-page-title">{title}</h1>
          {description && <p className="vg-page-description">{description}</p>}
        </div>
        {actions && <div>{actions}</div>}
      </div>
      {children}
    </div>
  );
}
