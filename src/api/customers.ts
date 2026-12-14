/**
 * Calls to /api/v1/customers (backend/app/api/v1/customers.py).
 *
 * Viewing needs `customers.view`; adding, editing, archiving and restoring
 * need `customers.manage`. The backend checks both on every request and again
 * inside each change; the screens only hide buttons as a convenience.
 *
 * Customer names and phone numbers are personal data: they are never written
 * to the console or to browser storage. Search text goes in the query
 * string, which the backend's request log does not record.
 */

import { apiRequest } from "./client";

export interface CustomerRecord {
  id: string;
  full_name: string;
  /** Exactly as typed (trimmed). Never reformatted by PrintFlow. */
  phone: string;
  is_active: boolean;
  /** ISO timestamps (UTC). */
  archived_at: string | null;
  created_at: string;
  updated_at: string;
}

/** Another active customer with the same phone number: a hint, never an error. */
export interface SamePhoneCustomer {
  id: string;
  full_name: string;
  phone: string;
}

export interface CustomerSaveResult {
  customer: CustomerRecord;
  same_phone: SamePhoneCustomer[];
}

export interface CustomerPage {
  customers: CustomerRecord[];
  total: number;
  limit: number;
  offset: number;
}

/** Same limits as backend/app/models/customer.py and services/customers.py. */
export const FULL_NAME_MAX_LENGTH = 100;
export const PHONE_MAX_LENGTH = 30;
export const SEARCH_MAX_LENGTH = 100;
export const PAGE_SIZE = 50;

const BASE = "/api/v1/customers";

function customerUrl(id: string, action?: string): string {
  return `${BASE}/${encodeURIComponent(id)}${action ? `/${action}` : ""}`;
}

export function listCustomers(
  options: { query?: string; includeArchived?: boolean; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<CustomerPage> {
  const params = new URLSearchParams();
  const query = options.query?.trim();
  if (query) params.set("q", query);
  if (options.includeArchived) params.set("include_archived", "true");
  params.set("limit", String(options.limit ?? PAGE_SIZE));
  params.set("offset", String(options.offset ?? 0));
  return apiRequest(`${BASE}?${params.toString()}`, { signal });
}

export function getCustomer(id: string): Promise<CustomerRecord> {
  return apiRequest(customerUrl(id));
}

export function createCustomer(body: { full_name: string; phone: string }): Promise<CustomerSaveResult> {
  return apiRequest(BASE, { method: "POST", body });
}

/** Send only the fields that changed. */
export function updateCustomer(id: string, body: { full_name?: string; phone?: string }): Promise<CustomerSaveResult> {
  return apiRequest(customerUrl(id), { method: "PATCH", body });
}

export function archiveCustomer(id: string): Promise<CustomerRecord> {
  return apiRequest(customerUrl(id, "archive"), { method: "POST" });
}

export function unarchiveCustomer(id: string): Promise<CustomerRecord> {
  return apiRequest(customerUrl(id, "unarchive"), { method: "POST" });
}
