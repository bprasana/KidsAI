import type { ReactNode } from "react";
import styles from "./AdminDashboard.module.css";

// Phase 9.2 — small reusable KPI card. Owns layout + accessibility but is
// agnostic to the actual metric being displayed (callers pass label + primary
// value + optional secondary subline / footer). Keeping this dumb makes the
// dashboard composition trivial.

export interface MetricCardProps {
  label: string;
  value: ReactNode;
  subline?: ReactNode;
  footer?: ReactNode;
  tone?: "neutral" | "ok" | "warn" | "alert";
  testId?: string;
  children?: ReactNode;
}

const TONE_CLASS: Record<NonNullable<MetricCardProps["tone"]>, string> = {
  neutral: styles.cardNeutral,
  ok: styles.cardOk,
  warn: styles.cardWarn,
  alert: styles.cardAlert,
};

export default function MetricCard({
  label,
  value,
  subline,
  footer,
  tone = "neutral",
  testId,
  children,
}: MetricCardProps) {
  return (
    <section
      className={`${styles.card} ${TONE_CLASS[tone]}`}
      data-testid={testId}
      aria-label={label}
    >
      <header className={styles.cardHeader}>
        <h3 className={styles.cardLabel}>{label}</h3>
      </header>
      <div className={styles.cardValue}>{value}</div>
      {subline && <div className={styles.cardSubline}>{subline}</div>}
      {children}
      {footer && <footer className={styles.cardFooter}>{footer}</footer>}
    </section>
  );
}
