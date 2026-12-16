import { apiRequest } from "./client";

export type AuditOutcome = "success" | "failure" | "denied";

export interface AuditEntry {
  id: string;
  occurred_at: string;
  actor_employee_id: string | null;
  actor_full_name: string | null;
  action: string;
  outcome: AuditOutcome;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, string | number | boolean | null> | null;
}

export interface AuditPage {
  entries: AuditEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface AuditFilters {
  action?: string;
  outcome?: AuditOutcome | "";
  dateFrom?: string;
  dateTo?: string;
  offset: number;
}

export function listAudit(filters: AuditFilters, signal?: AbortSignal): Promise<AuditPage> {
  const query = new URLSearchParams({ limit: "50", offset: String(filters.offset) });
  if (filters.action) query.set("action", filters.action);
  if (filters.outcome) query.set("outcome", filters.outcome);
  if (filters.dateFrom) query.set("date_from", filters.dateFrom);
  if (filters.dateTo) query.set("date_to", filters.dateTo);
  return apiRequest<AuditPage>(`/api/v1/audit?${query}`, { signal });
}
