export type Severity = "WARN" | "CRIT";
export type Status = "open" | "resolved";

export interface KpiSnapshot {
  id: number;
  ts_start: string;
  ts_end: string;
  scope_level: string;
  scope_ids: Record<string, unknown>;
  segment: Record<string, unknown>;
  metrics: Record<string, unknown>;
  window: string;
}

export interface Incident {
  id: number;
  created_at: string;
  detector: string;
  severity: Severity;
  scope_level: string;
  scope_ids: Record<string, unknown>;
  segment: Record<string, unknown>;
  window_current: string;
  window_baseline: string;
  evidence: Record<string, unknown>;
  status: Status;
}

export interface Recommendation {
  id: number;
  created_at: string;
  source: string;
  severity: Severity;
  priority: "low" | "medium" | "high";
  scope: Record<string, unknown>;
  kpi_window: Record<string, unknown>;
  payload: Record<string, unknown>;
  status: Status;
}
