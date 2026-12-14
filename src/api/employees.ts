/**
 * Calls to /api/v1/employees (backend/app/api/v1/employees.py).
 *
 * Every one of these routes requires the `employees.manage` permission. The
 * backend checks it on every request and again inside each change, so hiding
 * the Employees screen from other roles is only a convenience, not the
 * protection.
 *
 * Temporary passwords are passed straight to the request body and never kept
 * after the form is cleared.
 */

import { apiRequest } from "./client";

export type RoleName = "admin" | "cashier" | "operator";

/** Same order and labels as ROLE_LABELS in backend/app/auth/roles.py. */
export const ROLE_OPTIONS: { value: RoleName; label: string }[] = [
  { value: "admin", label: "Owner/Admin" },
  { value: "cashier", label: "Cashier/Front desk" },
  { value: "operator", label: "Operator" },
];

export interface EmployeeRecord {
  id: string;
  username: string;
  full_name: string;
  role: RoleName;
  role_label: string;
  is_active: boolean;
  is_locked: boolean;
  /** ISO timestamps (UTC) or null. */
  locked_until: string | null;
  must_change_password: boolean;
  last_login_at: string | null;
  created_at: string;
  archived_at: string | null;
}

const BASE = "/api/v1/employees";

export async function listEmployees(): Promise<EmployeeRecord[]> {
  const result = await apiRequest<{ employees: EmployeeRecord[] }>(BASE);
  return result.employees;
}

export function createEmployee(body: {
  username: string;
  full_name: string;
  role: RoleName;
  temporary_password: string;
}): Promise<EmployeeRecord> {
  return apiRequest(BASE, { method: "POST", body });
}

export function updateEmployee(id: string, body: { full_name?: string; role?: RoleName }): Promise<EmployeeRecord> {
  return apiRequest(`${BASE}/${encodeURIComponent(id)}`, { method: "PATCH", body });
}

export function resetEmployeePassword(id: string, temporaryPassword: string): Promise<EmployeeRecord> {
  return apiRequest(`${BASE}/${encodeURIComponent(id)}/reset-password`, {
    method: "POST",
    body: { temporary_password: temporaryPassword },
  });
}

export type StatusAction = "deactivate" | "reactivate" | "unlock";

export function changeEmployeeStatus(id: string, action: StatusAction): Promise<EmployeeRecord> {
  return apiRequest(`${BASE}/${encodeURIComponent(id)}/${action}`, { method: "POST" });
}
