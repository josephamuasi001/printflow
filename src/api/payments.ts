import { apiRequest } from "./client";
import type { MoneyState } from "./money";

export type PaymentMethod = "cash" | "mobile_money" | "bank_transfer";

export interface PaymentOrder {
  order_id: string;
  order_number: string;
  status: string;
  customer_name: string | null;
  total_pesewas: number | null;
  paid_pesewas: number;
  balance_due_pesewas: number | null;
}

export interface PaymentRecord {
  id: string;
  method: PaymentMethod;
  method_label: string;
  received_pesewas: number;
  received: string;
  change_pesewas: number;
  change: string;
  applied_pesewas: number;
  applied: string;
  balance_after_pesewas: number;
  balance_after: string;
  receipt_number: string;
  /** T4: the Mobile Money transaction ID (a bank transfer may carry its reference). */
  transaction_id: string | null;
  employee: { id: string; full_name: string | null };
  created_at: string;
  /** A1: confirmed only when the Owner/Admin has checked it. */
  money_state: MoneyState;
}

export interface PaymentHistory {
  order: PaymentOrder;
  payments: PaymentRecord[];
  /** A1: the order's money; null when nothing is paid. */
  money_state: Exclude<MoneyState, "not_handed_over"> | null;
}

export interface PaymentPage {
  orders: PaymentOrder[];
  total: number;
  limit: number;
  offset: number;
}

export interface PaymentReceipt {
  receipt_number: string;
  order_number: string;
  order_status: string;
  customer_name: string | null;
  employee_name: string;
  method: PaymentMethod;
  method_label: string;
  received_pesewas: number;
  received: string;
  change_pesewas: number;
  change: string;
  applied_pesewas: number;
  applied: string;
  total_pesewas: number;
  total: string;
  balance_before_pesewas: number;
  balance_before: string;
  balance_after_pesewas: number;
  balance_after: string;
  /** T4: the MoMo transaction ID (or bank reference). */
  transaction_id?: string | null;
  created_at: string;
}

const BASE = "/api/v1/payments";

export function listPaymentOrders(query: string, offset = 0, signal?: AbortSignal): Promise<PaymentPage> {
  const params = new URLSearchParams({ limit: "50", offset: String(offset) });
  if (query.trim()) params.set("q", query.trim());
  return apiRequest(`${BASE}/orders?${params.toString()}`, { signal });
}

export function getOrderPayments(orderId: string): Promise<PaymentHistory> {
  return apiRequest(`${BASE}/orders/${encodeURIComponent(orderId)}`);
}

export interface PaymentOptions {
  /**
   * G5 "Paid": the balance the screen showed. If the balance changed
   * meanwhile the backend records nothing and answers 409 ``balance_changed``.
   */
  expectedBalancePesewas?: number;
  /** T4: required for Mobile Money, unique; optional for a bank transfer; none for cash. */
  transactionId?: string;
}

/** Cash needs the person's open cash shift (409 ``shift_required``). */
export function recordPayment(
  orderId: string,
  method: PaymentMethod,
  amount: string,
  idempotencyKey: string,
  options: PaymentOptions = {},
): Promise<PaymentHistory> {
  const body: Record<string, unknown> = { method, amount, idempotency_key: idempotencyKey };
  if (options.expectedBalancePesewas !== undefined) body.expected_balance_pesewas = options.expectedBalancePesewas;
  if (method !== "cash" && options.transactionId?.trim()) body.transaction_id = options.transactionId.trim();
  return apiRequest(`${BASE}/orders/${encodeURIComponent(orderId)}`, { method: "POST", body });
}

export function issuePaymentReceipt(paymentId: string): Promise<PaymentReceipt> {
  return apiRequest(`${BASE}/${encodeURIComponent(paymentId)}/receipt`, { method: "POST" });
}
