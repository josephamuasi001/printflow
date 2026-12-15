/**
 * Calls to /api/v1/portal (backend/app/api/v1/portal.py), Phase 7.
 *
 * `portal.review` (Cashier, Owner/Admin): status, QR code, requests, start
 * review, accept, reject. `portal.manage` (Owner/Admin): turn the portal on
 * or off, its address and port, a new access key, which services it offers.
 * Accepting also needs `orders.manage` (and `customers.manage` to add a new
 * customer); the backend checks everything again.
 *
 * Requests contain customers' names, phone numbers and file names: never
 * logged or stored.
 */

import { apiFile, apiRequest } from "./client";

export interface PortalStatus {
  enabled: boolean;
  running: boolean;
  host: string | null;
  port: number;
  /** The address in the QR code (contains the access key). */
  url: string | null;
  /** Why it is not running although it is on, e.g. "cannot_listen". */
  error: string | null;
  /** This PC's addresses on its networks. */
  addresses: string[];
}

export type RequestStatus = "submitted" | "under_review" | "accepted" | "rejected";

export interface RequestItem {
  id: string;
  name: string;
  type: string;
  type_label: string;
  size_bytes: number;
  page_count: number | null;
  customer_pages: number | null;
  document_id: string | null;
  document_status: string | null;
  preview_pages: number;
  service_id: string | null;
  service_name: string | null;
  copies: number;
  pricing_inputs: Record<string, unknown> | null;
  note: string | null;
  estimate_pesewas: number | null;
  estimate: string | null;
  unpriced_reason: string | null;
}

export interface CustomerMatch {
  id: string;
  full_name: string;
  phone: string;
}

export interface PortalRequest {
  id: string;
  reference: string;
  status: RequestStatus;
  status_label: string;
  customer_name: string;
  phone: string;
  customer_note: string | null;
  submitted_at: string | null;
  estimate_pesewas: number | null;
  estimate: string | null;
  unpriced_items: number | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  decided_by: string | null;
  decided_at: string | null;
  rejection_message: string | null;
  order_id: string | null;
  order_number: string | null;
  /** Empty in lists; filled when one request is opened. */
  items: RequestItem[];
  same_phone_customers: CustomerMatch[];
}

export type CustomerMode = "existing" | "new" | "walk_in";

export interface AcceptLine {
  item_id: string;
  description?: string;
  copies?: number;
  colour_mode?: "black_white" | "colour";
  notes?: string;
  use_customer_choices?: boolean;
}

export interface AcceptBody {
  customer: CustomerMode;
  customer_id?: string;
  full_name?: string;
  phone?: string;
  lines?: AcceptLine[];
  due_date?: string;
  is_urgent?: boolean;
}

export const DEFAULT_PORT = 8380;
export const MESSAGE_MIN_LENGTH = 3;
export const MESSAGE_MAX_LENGTH = 500;

/** Why a file has no estimate, in staff words. */
export const UNPRICED_LABELS: Record<string, string> = {
  no_service: "Customer did not choose a service",
  pages_unknown: "Page count unknown",
  no_price_list: "No published price list",
  service_unavailable: "Service no longer offered",
  service_not_priced: "Service has no prices",
  not_offered: "No price for this combination",
};

export const LISTEN_ERRORS: Record<string, string> = {
  cannot_listen:
    "The portal could not start on this address and port. Check that the PC is still on that network and that no other program uses the port.",
  did_not_start: "The portal did not start. Try saving again; if it persists, restart PrintFlow.",
};

const BASE = "/api/v1/portal";
const id = encodeURIComponent;

export function getPortalStatus(): Promise<PortalStatus> {
  return apiRequest(`${BASE}/status`);
}

export async function getQrSvg(): Promise<Blob> {
  return apiFile(`${BASE}/qr.svg`);
}

export function savePortalSettings(body: { enabled: boolean; host: string | null; port: number }): Promise<PortalStatus> {
  return apiRequest(`${BASE}/settings`, { method: "PUT", body });
}

export function newAccessKey(): Promise<PortalStatus> {
  return apiRequest(`${BASE}/settings/new-key`, { method: "POST" });
}

export function setServiceOnPortal(serviceId: string, visible: boolean): Promise<{ id: string; name: string; portal_visible: boolean }> {
  return apiRequest(`${BASE}/services/${id(serviceId)}`, { method: "PUT", body: { visible } });
}

export async function listRequests(status?: RequestStatus): Promise<PortalRequest[]> {
  const result = await apiRequest<{ requests: PortalRequest[] }>(`${BASE}/requests${status ? `?status=${id(status)}` : ""}`);
  return result.requests;
}

export function getRequest(requestId: string): Promise<PortalRequest> {
  return apiRequest(`${BASE}/requests/${id(requestId)}`);
}

export function startReview(requestId: string): Promise<PortalRequest> {
  return apiRequest(`${BASE}/requests/${id(requestId)}/review`, { method: "POST" });
}

export function acceptRequest(requestId: string, body: AcceptBody): Promise<PortalRequest> {
  return apiRequest(`${BASE}/requests/${id(requestId)}/accept`, { method: "POST", body });
}

export function rejectRequest(requestId: string, message: string): Promise<PortalRequest> {
  return apiRequest(`${BASE}/requests/${id(requestId)}/reject`, { method: "POST", body: { message } });
}
