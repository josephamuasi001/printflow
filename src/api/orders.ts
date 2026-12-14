/**
 * Calls to /api/v1/orders and /api/v1/settings/order-number-code
 * (backend/app/api/v1/orders.py and settings.py).
 *
 * The backend decides everything: who may see an order (operators see open
 * orders only, without phone numbers), which status changes are allowed and
 * whether a reason is needed. Each order comes with an `allowed` block that
 * says what THIS employee may do with it now; the screens only use that to
 * choose which buttons to show. The backend checks again on every request.
 *
 * Every change sends the `version` the screen loaded. If someone else saved
 * the order in between, the backend answers 409 `order_changed` instead of
 * overwriting their change.
 */

import { apiRequest } from "./client";

export type OrderStatus = "received" | "in_progress" | "ready_for_pickup" | "collected" | "cancelled";
export type ColourMode = "black_white" | "colour";

/** Same order and labels as STATUS_LABELS in backend/app/models/order.py. */
export const STATUS_LABELS: Record<OrderStatus, string> = {
  received: "Received",
  in_progress: "In progress",
  ready_for_pickup: "Ready for pickup",
  collected: "Collected",
  cancelled: "Cancelled",
};
export const OPEN_STATUSES: OrderStatus[] = ["received", "in_progress", "ready_for_pickup"];

/** Same labels as COLOUR_MODE_LABELS in backend/app/models/order_line.py. */
export const COLOUR_MODE_OPTIONS: { value: ColourMode; label: string }[] = [
  { value: "black_white", label: "Black and white" },
  { value: "colour", label: "Colour" },
];

/** Limits from the backend models (the backend checks them again). */
export const LIMITS = {
  maxLines: 100,
  descriptionMax: 300,
  lineNotesMax: 1000,
  maxCopies: 10_000,
  walkInNameMax: 100,
  customerNotesMax: 2000,
  reasonMin: 3,
  reasonMax: 500,
  searchMax: 100,
} as const;
export const PAGE_SIZE = 50;

export interface CustomerRef {
  id: string;
  full_name: string;
  /** null for viewers without customers.view (operators). */
  phone: string | null;
  is_active: boolean;
}

export interface EmployeeRef {
  id: string;
  full_name: string;
}

export interface OrderLine {
  id: string;
  line_no: number;
  description: string;
  copies: number;
  colour_mode: ColourMode;
  colour_mode_label: string;
  notes: string | null;
  /** Removed lines are kept (and listed after the active ones). */
  removed_at: string | null;
}

export interface StatusOption {
  status: OrderStatus;
  label: string;
  reason_required: boolean;
}

/** What the signed-in employee may do with this order right now. */
export interface AllowedActions {
  edit: boolean;
  edit_requires_reason: boolean;
  cancel: boolean;
  statuses: StatusOption[];
}

export interface OrderSummary {
  id: string;
  order_number: string;
  status: OrderStatus;
  status_label: string;
  is_urgent: boolean;
  /** "YYYY-MM-DD" or null. */
  due_date: string | null;
  customer: CustomerRef | null;
  walk_in_name: string | null;
  line_count: number;
  total_copies: number;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface Order {
  id: string;
  order_number: string;
  status: OrderStatus;
  status_label: string;
  status_changed_at: string;
  is_urgent: boolean;
  due_date: string | null;
  customer: CustomerRef | null;
  walk_in_name: string | null;
  customer_notes: string | null;
  cancel_reason: string | null;
  cancelled_at: string | null;
  collected_at: string | null;
  created_by: EmployeeRef;
  version: number;
  created_at: string;
  updated_at: string;
  lines: OrderLine[];
  allowed: AllowedActions;
}

export interface OrderPage {
  orders: OrderSummary[];
  total: number;
  limit: number;
  offset: number;
}

export type OrderEventType =
  | "created"
  | "edited"
  | "line_added"
  | "line_changed"
  | "line_removed"
  | "status_changed"
  | "cancelled";

export interface OrderEvent {
  id: string;
  event_type: OrderEventType;
  from_status: OrderStatus | null;
  to_status: OrderStatus | null;
  reason: string | null;
  /** Which fields changed; never names, phone numbers or notes. */
  details: Record<string, unknown> | null;
  employee: EmployeeRef;
  occurred_at: string;
}

export interface LineInput {
  description: string;
  copies: number;
  colour_mode: ColourMode;
  notes?: string | null;
}

export interface NumberCodeStatus {
  code: string;
  year: number;
  /** true once this year has an order: the code can no longer change this year. */
  locked: boolean;
  example: string;
}

const BASE = "/api/v1/orders";

function orderUrl(id: string, rest = ""): string {
  return `${BASE}/${encodeURIComponent(id)}${rest}`;
}

export interface OrderFilters {
  query?: string;
  /** Empty or absent = every status this employee may see. */
  statuses?: OrderStatus[];
  urgentOnly?: boolean;
  customerId?: string;
  sort?: "newest" | "due";
  offset?: number;
  limit?: number;
}

export function listOrders(filters: OrderFilters, signal?: AbortSignal): Promise<OrderPage> {
  const params = new URLSearchParams();
  const query = filters.query?.trim();
  if (query) params.set("q", query);
  for (const status of filters.statuses ?? []) params.append("status", status);
  if (filters.urgentOnly) params.set("urgent", "true");
  if (filters.customerId) params.set("customer_id", filters.customerId);
  params.set("sort", filters.sort ?? "newest");
  params.set("limit", String(filters.limit ?? PAGE_SIZE));
  params.set("offset", String(filters.offset ?? 0));
  return apiRequest(`${BASE}?${params.toString()}`, { signal });
}

/** A customer's orders, all statuses (needs orders.view_all). */
export function listCustomerOrders(customerId: string, offset = 0, signal?: AbortSignal): Promise<OrderPage> {
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  return apiRequest(`/api/v1/customers/${encodeURIComponent(customerId)}/orders?${params.toString()}`, { signal });
}

export function getOrder(id: string): Promise<Order> {
  return apiRequest(orderUrl(id));
}

export function getOrderHistory(id: string): Promise<OrderEvent[]> {
  return apiRequest<{ events: OrderEvent[] }>(orderUrl(id, "/history")).then((result) => result.events);
}

export function createOrder(body: {
  customer_id?: string | null;
  walk_in_name?: string | null;
  customer_notes?: string | null;
  due_date?: string | null;
  is_urgent: boolean;
  lines: LineInput[];
}): Promise<Order> {
  return apiRequest(BASE, { method: "POST", body });
}

/** Only the fields included are changed; null clears an optional field. */
export interface OrderChanges {
  customer_id?: string | null;
  walk_in_name?: string | null;
  customer_notes?: string | null;
  due_date?: string | null;
  is_urgent?: boolean;
}

interface Versioned {
  version: number;
  reason?: string | null;
}

export function updateOrder(id: string, body: OrderChanges & Versioned): Promise<Order> {
  return apiRequest(orderUrl(id), { method: "PATCH", body });
}

export function addOrderLine(id: string, body: LineInput & Versioned): Promise<Order> {
  return apiRequest(orderUrl(id, "/lines"), { method: "POST", body });
}

export function updateOrderLine(id: string, lineId: string, body: Partial<LineInput> & Versioned): Promise<Order> {
  return apiRequest(orderUrl(id, `/lines/${encodeURIComponent(lineId)}`), { method: "PATCH", body });
}

export function removeOrderLine(id: string, lineId: string, body: Versioned): Promise<Order> {
  return apiRequest(orderUrl(id, `/lines/${encodeURIComponent(lineId)}/remove`), { method: "POST", body });
}

export function changeOrderStatus(id: string, body: Versioned & { to_status: OrderStatus }): Promise<Order> {
  return apiRequest(orderUrl(id, "/status"), { method: "POST", body });
}

export function cancelOrder(id: string, body: { version: number; reason: string }): Promise<Order> {
  return apiRequest(orderUrl(id, "/cancel"), { method: "POST", body });
}

const CODE_URL = "/api/v1/settings/order-number-code";

export function getNumberCode(): Promise<NumberCodeStatus> {
  return apiRequest(CODE_URL);
}

export function setNumberCode(code: string): Promise<NumberCodeStatus> {
  return apiRequest(CODE_URL, { method: "PUT", body: { code } });
}
