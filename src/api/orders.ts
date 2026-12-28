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
 *
 * Prices (Phase 6): a line may be priced with a service from the catalogue.
 * The screen sends only the CHOICES (service, options, pages, size…); the
 * backend calculates the price inside the same transaction and returns it.
 * Prices, totals and adjustments are only present for employees with
 * `pricing.view` (operators get none).
 *
 * Portal orders (Phase 12): a customer can send an order from their phone on
 * the shop's Wi-Fi. It arrives as Received with no employee as its creator
 * (`source: "portal"`), and must be accepted (`acceptOrder`) before work can
 * start. The customer also says how they will pay (cash or MoMo); staff
 * still record every payment themselves.
 */

import { apiRequest } from "./client";
import type { ChargeRecord, TaxAmount } from "./pricing";

export type OrderStatus = "received" | "in_progress" | "ready_for_pickup" | "collected" | "cancelled";
export type ColourMode = "black_white" | "colour";
export type OrderSource = "desk" | "portal";
export type PaymentChoice = "cash" | "mobile_money";

/** How a portal customer said they will pay. */
export const PAYMENT_CHOICE_LABELS: Record<PaymentChoice, string> = {
  cash: "Cash at the counter",
  mobile_money: "Mobile Money (MoMo)",
};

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

/** The choices a line is priced with (as sent, and as stored on the line). */
export interface LinePricingInput {
  service_id: string;
  selections: Record<string, string>;
  /** Per-unit services only (pages scanned, hours…), as text; others use the copies. */
  quantity?: string | null;
  pages?: number | null;
  sides?: "single" | "double" | null;
  /** Metres as text, area services only. */
  width_m?: string | null;
  height_m?: string | null;
  addons: { key: string; quantity: string }[];
  /** K1 some pages in colour (printing, colour chosen): e.g. "1, 3, 7-9". */
  colour_pages?: string | null;
  /** O1 (printing): null = Automatic. Free: never changes the price. */
  orientation?: "portrait" | "landscape" | null;
}

/** A line's price as the backend calculated and stored it (a snapshot). */
export interface LinePrice {
  service_id: string;
  service_name: string;
  price_list_version_id: string;
  price_list_version_no: number;
  inputs: {
    service_id: string;
    selections: Record<string, string>;
    quantity: string | null;
    pages: number | null;
    sides: "single" | "double" | null;
    width_m: string | null;
    height_m: string | null;
    addons: { key: string; quantity: string }[];
    /** Stored form, e.g. "1,3,7-9". */
    colour_pages?: string | null;
    orientation?: "portrait" | "landscape" | null;
  };
  charges: ChargeRecord[];
  subtotal_pesewas: number;
  subtotal: string;
  printed_sides: number | null;
  sheets: number | null;
  area_m2: string | null;
  billable_area_m2: string | null;
  priced_at: string;
}

export interface OrderLine {
  id: string;
  line_no: number;
  description: string;
  copies: number;
  /** null for priced lines of services without colour (binding, typing…). */
  colour_mode: ColourMode | null;
  colour_mode_label: string | null;
  /** K1: the colour pages ("1, 3, 7–9") when only some pages are in colour; shown to everyone. */
  colour_pages?: string | null;
  /** Pages per copy of a priced printing line. */
  page_count?: number | null;
  /** O1: null = Automatic (as the file is). */
  orientation?: "portrait" | "landscape" | null;
  notes: string | null;
  /** Removed lines are kept (and listed after the active ones). */
  removed_at: string | null;
  /** Absent without pricing.view; null = not priced yet. */
  price?: LinePrice | null;
}

export type AdjustmentKind = "percent_discount" | "amount_discount" | "surcharge";

export interface Adjustment {
  id: string;
  kind: AdjustmentKind;
  kind_label: string;
  basis_points: number | null;
  percent: string | null;
  amount_pesewas: number | null;
  /** Effect on the order now (negative for discounts); null once voided. */
  effect_pesewas: number | null;
  effect: string | null;
  reason: string;
  created_by: EmployeeRef;
  created_at: string;
  voided_at: string | null;
  voided_by: EmployeeRef | null;
  void_reason: string | null;
}

export interface OrderPricing {
  /** Every active line priced; the totals are null otherwise. */
  is_priced: boolean;
  unpriced_lines: number;
  subtotal_pesewas: number | null;
  subtotal: string | null;
  adjustments_pesewas: number | null;
  adjustments_total: string | null;
  taxes: TaxAmount[];
  tax_pesewas: number | null;
  total_pesewas: number | null;
  total: string | null;
  /** Voided ones included. */
  adjustments: Adjustment[];
  /** Open, priced, and this employee may add discounts. */
  can_adjust: boolean;
  /** No cashier limit for this employee (Owner/Admin). */
  adjust_unlimited: boolean;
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
  /** A portal order this employee may accept now. */
  accept: boolean;
  /** C2: the order never took a payment and this employee may delete it. */
  delete?: boolean;
  /** T1: a file was printed, so this employee can't change or remove lines (only the Owner/Admin can, with a reason). */
  lines_locked?: boolean;
  /** An untouched portal order (not accepted, no payment, nothing printed) this employee may reject. */
  reject?: boolean;
}

/** C2: a deleted order (hidden from lists; nothing erased). */
export interface OrderDeleted {
  deleted_at: string;
  deleted_by: EmployeeRef | null;
  reason: string;
}

/** The customer's request behind a portal order. */
/** Guided workflow stage (worked out by the backend from the order's records). */
export type OrderStage = "accept" | "review" | "print" | "checkout" | "complete" | "ready" | "collected" | "cancelled";

/** Where the order stands. Amounts only for viewers who see prices. */
export interface OrderProgress {
  stage: OrderStage;
  /** Portal orders; desk orders skip the Accept stage. */
  needs_acceptance: boolean;
  files_required: number;
  files_printed: number;
  is_priced: boolean;
  fully_paid: boolean;
  ready_at: string | null;
  /** The next required file to print (only for employees who can view documents). */
  next_file?: { id: string; name: string; ready: boolean };
  total_pesewas?: number | null;
  paid_pesewas?: number | null;
  balance_pesewas?: number | null;
  balance?: string | null;
  /** A1: paid money waits for the Owner/Admin's check (only for viewers who see prices). */
  money_state?: "checked" | "not_found" | "awaiting_check" | null;
}

export interface PortalRequestRef {
  reference: string;
  /** As the customer typed it. */
  customer_name: string;
  /** null for viewers without customers.view (operators). */
  phone: string | null;
  submitted_at: string | null;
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
  source: OrderSource;
  /** W-series: sent through the online portal (pays and prints like a Wi-Fi order). */
  online?: boolean;
  /** A portal order nobody has accepted yet. */
  awaiting_acceptance: boolean;
  /** C2: listed only when the Owner asks to see deleted orders. */
  deleted?: boolean;
  line_count: number;
  total_copies: number;
  version: number;
  created_at: string;
  updated_at: string;
  /** Absent without pricing.view; null = not fully priced. */
  total_pesewas?: number | null;
  total?: string | null;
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
  /** null: the customer sent it from the portal. */
  created_by: EmployeeRef | null;
  source: OrderSource;
  /** W-series: sent through the online portal (pays and prints like a Wi-Fi order). */
  online?: boolean;
  /** W3: the MoMo transaction ID the online customer typed (check it before recording the payment). */
  momo_claim_id?: string | null;
  momo_claim_at?: string | null;
  accepted_at: string | null;
  accepted_by: EmployeeRef | null;
  /** Portal orders: how the customer said they will pay. */
  payment_choice: PaymentChoice | null;
  /** Portal orders only. */
  portal: PortalRequestRef | null;
  version: number;
  created_at: string;
  updated_at: string;
  lines: OrderLine[];
  allowed: AllowedActions;
  progress: OrderProgress;
  /** G5: staff confirmed they told the customer it is ready (null until then). */
  notification: OrderNotification | null;
  /** C2: present only on a deleted order. */
  deleted?: OrderDeleted | null;
  /** Absent without pricing.view (operators). */
  pricing?: OrderPricing;
}

export interface OrderNotification {
  method: "sms";
  sent_at: string;
  sent_by: string | null;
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
  | "cancelled"
  | "accepted";

export interface OrderEvent {
  id: string;
  event_type: OrderEventType;
  from_status: OrderStatus | null;
  to_status: OrderStatus | null;
  reason: string | null;
  /** Which fields changed; never names, phone numbers or notes. */
  details: Record<string, unknown> | null;
  /** null: the customer sent the order from the portal. */
  employee: EmployeeRef | null;
  occurred_at: string;
}

export interface LineInput {
  description: string;
  copies: number;
  /** Required for unpriced lines; priced lines take it from their choices. */
  colour_mode?: ColourMode | null;
  notes?: string | null;
  pricing?: LinePricingInput | null;
}

/** What the customer may be told (no reasons, notes, phone numbers or staff names). */
export interface PriceSummary {
  order_number: string;
  customer_name: string | null;
  status_label: string;
  is_priced: boolean;
  lines: {
    line_no: number;
    description: string;
    copies: number;
    service_name: string | null;
    charges: { label: string; quantity: string; unit: string; unit_price: string | null; amount: string }[];
    subtotal: string | null;
  }[];
  subtotal: string | null;
  adjustments: { label: string; amount: string }[];
  taxes: TaxAmount[];
  total: string | null;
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
  source?: OrderSource;
  /** Portal orders nobody has accepted yet. */
  awaitingAcceptance?: boolean;
  /** C2: the Owner/Admin may also list deleted orders. */
  includeDeleted?: boolean;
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
  if (filters.source) params.set("source", filters.source);
  if (filters.awaitingAcceptance) params.set("awaiting_acceptance", "true");
  if (filters.includeDeleted) params.set("include_deleted", "true");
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
  /** With the walk-in's name: they are added to Customers, or matched if already there. */
  walk_in_phone?: string | null;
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

/** T3: price a line with the pages the backend counts from its files (never typed). */
export function priceLineFromFiles(id: string, lineId: string, body: Versioned & { pricing: LinePricingInput }): Promise<Order> {
  return apiRequest(orderUrl(id, `/lines/${encodeURIComponent(lineId)}/price-from-files`), { method: "POST", body });
}

export function removeOrderLine(id: string, lineId: string, body: Versioned): Promise<Order> {
  return apiRequest(orderUrl(id, `/lines/${encodeURIComponent(lineId)}/remove`), { method: "POST", body });
}

export function changeOrderStatus(id: string, body: Versioned & { to_status: OrderStatus }): Promise<Order> {
  return apiRequest(orderUrl(id, "/status"), { method: "POST", body });
}

/** Accept an order a customer sent from the portal (the status stays Received). */
export function acceptOrder(id: string, body: { version: number }): Promise<Order> {
  return apiRequest(orderUrl(id, "/accept"), { method: "POST", body });
}

/** G5: staff sent the "ready for pickup" SMS themselves; PrintFlow records it (customers.view). */
export function recordCustomerNotified(id: string): Promise<Order> {
  return apiRequest(orderUrl(id, "/customer-notified"), { method: "POST", body: { method: "sms" } });
}

/** C2: delete an unwanted, unpaid order (a reason is required; the audit log records it). */
export function deleteOrder(id: string, body: { version: number; reason: string }): Promise<Order> {
  return apiRequest(orderUrl(id, "/delete"), { method: "POST", body });
}

export function cancelOrder(id: string, body: { version: number; reason: string }): Promise<Order> {
  return apiRequest(orderUrl(id, "/cancel"), { method: "POST", body });
}

/** Reject a customer's portal order nobody accepted yet (cashiers too; no payment, nothing printed). */
export function rejectPortalOrder(id: string, body: { version: number; reason: string }): Promise<Order> {
  return apiRequest(orderUrl(id, "/reject"), { method: "POST", body });
}

/**
 * A discount or surcharge with a reason. Cashiers: percentage discounts up to
 * the limit; anything else answers 403 `owner_admin_required` (an Owner/Admin
 * must sign in on their own account and add it).
 */
export function addAdjustment(
  id: string,
  body: { version: number; kind: AdjustmentKind; percent?: string; amount?: string; reason: string },
): Promise<Order> {
  return apiRequest(orderUrl(id, "/adjustments"), { method: "POST", body });
}

export function voidAdjustment(id: string, adjustmentId: string, body: { version: number; reason: string }): Promise<Order> {
  return apiRequest(orderUrl(id, `/adjustments/${encodeURIComponent(adjustmentId)}/void`), { method: "POST", body });
}

export function getPriceSummary(id: string): Promise<PriceSummary> {
  return apiRequest(orderUrl(id, "/price-summary"));
}

const CODE_URL = "/api/v1/settings/order-number-code";

export function getNumberCode(): Promise<NumberCodeStatus> {
  return apiRequest(CODE_URL);
}

export function setNumberCode(code: string): Promise<NumberCodeStatus> {
  return apiRequest(CODE_URL, { method: "PUT", body: { code } });
}
