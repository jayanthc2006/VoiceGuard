import type { ReactNode } from "react";

export interface CardProps {
  title?: string;
  subtitle?: string;
  headerAction?: ReactNode;
  children: ReactNode;
}

export function Card({ title, subtitle, headerAction, children }: CardProps) {
  return (
    <section className="vg-card">
      {(title || headerAction) && (
        <header className="vg-card-header">
          <div>
            {title && <h2 className="vg-card-title">{title}</h2>}
            {subtitle && <p className="vg-card-subtitle">{subtitle}</p>}
          </div>
          {headerAction}
        </header>
      )}
      <div className="vg-card-body">{children}</div>
    </section>
  );
}
