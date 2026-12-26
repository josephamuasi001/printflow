import { apiRequest } from "./client";
import type { EmployeeRef } from "./cashShifts";

/**
 * A-series: the admin money check. Staff hand over their money (no count);
 * the Owner/Admin counts the cash, checks each Mobile Money / bank payment
 * and accepts. Until then the money is "awaiting admin check".
 */
export type MoneyState = "checked" | "not_found" | "awaiting_check" | "not_handed_over";

export const MONEY_STATE_LABELS: Record<MoneyState, string> = {
  checked: "Checked by admin",
  not_found: "Not found by admin",
  awaiting_check: "Awaiting admin check",
  not_handed_over: "Not handed over yet",
};

export interface MoneyPayment {
  id: string;
  order_id: string;
  order_number: string;
  method: "cash" | "mobile_money" | "bank_transfer";
  applied_pesewas: number;
  applied: string;
  transaction_id: string | null;
  recorded_at: string;
  state: MoneyState;
  /** MoMo / bank, after the check. */
  found: boolean | null;
}

export interface MoneyCheckResult {
  checked_at: string;
  checked_by: EmployeeRef;
  counted_cash_pesewas: number | null;
  counted_cash: string | null;
  cash_difference_pesewas: number | null;
  cash_difference: string | null;
  missing_pesewas: number;
  missing: string;
  shortfall_pesewas: number;
  shortfall: string;
  note: string | null;
}

export interface Handover {
  id: string;
  employee: EmployeeRef;
  handed_at: string;
  handed_by: EmployeeRef;
  has_cash_shift: boolean;
  cash_payments: number;
  /** Hidden (null) from the person while it waits for the check. */
  opening_float_pesewas: number | null;
  cash_pesewas: number | null;
  expected_cash_pesewas: number | null;
  expected_cash: string | null;
  momo_pesewas: number;
  bank_pesewas: number;
  payments: MoneyPayment[];
  check: MoneyCheckResult | null;
}

export interface PendingMoney {
  has_cash_shift: boolean;
  cash_payments: number;
  opening_float_pesewas: number | null;
  cash_pesewas: number | null;
  expected_cash_pesewas: number | null;
  momo_pesewas: number;
  bank_pesewas: number;
  /** MoMo / bank (and, for the Owner/Admin, cash too). */
  payments: MoneyPayment[];
  oldest_at: string | null;
}

export interface MyMoney {
  pending: PendingMoney;
  /** Handed over, not checked yet. */
  waiting: Handover[];
  /** False while a handed-over cash shift waits for the check. */
  can_take_cash: boolean;
  /** Owner/Admin: their own money is checked when recorded; they close their own shift. */
  checks_own_money: boolean;
}

const MONEY = "/api/v1/money";

export function getMyMoney(): Promise<MyMoney> {
  return apiRequest(`${MONEY}/mine`);
}

/** Hand over your money. Nothing is counted here: the Owner/Admin counts. */
export function handOver(): Promise<Handover> {
  return apiRequest(`${MONEY}/handovers`, { method: "POST", body: {} });
}

// --- The Owner/Admin's side (A3) ------------------------------------------------------------------

export interface MoneyCheckWarning {
  awaiting_handovers: number;
  /** Takings waiting for the check (not the float). */
  awaiting_pesewas: number;
  /** Staff with money not handed over yet. */
  people_holding: number;
  held_pesewas: number;
  oldest_at: string | null;
}

export interface PersonPending {
  employee: EmployeeRef;
  pending: PendingMoney;
}

export interface MoneyOverview {
  not_handed_over: PersonPending[];
  not_handed_over_pesewas: number;
  awaiting_check: Handover[];
  awaiting_pesewas: number;
}

export interface PersonDay {
  employee: EmployeeRef;
  payments: number;
  checked_pesewas: number;
  not_found_pesewas: number;
  awaiting_check_pesewas: number;
  not_handed_over_pesewas: number;
  /** From the admin's checks made this day. */
  cash_difference_pesewas: number;
  missing_pesewas: number;
}

export interface MoneyDay {
  day: string;
  payments: number;
  /** Every payment of the day is checked (or found missing). */
  accepted: boolean;
  accepted_at: string | null;
  people: PersonDay[];
  handovers: Handover[];
}

export function getMoneyOverview(signal?: AbortSignal): Promise<MoneyOverview> {
  return apiRequest(`${MONEY}/overview`, { signal });
}

export function getMoneyDay(day: string, signal?: AbortSignal): Promise<MoneyDay> {
  return apiRequest(`${MONEY}/days/${encodeURIComponent(day)}`, { signal });
}

/** Owner/Admin: hand over for someone who left without doing it. */
export function handOverFor(employeeId: string): Promise<Handover> {
  return apiRequest(`${MONEY}/handovers`, { method: "POST", body: { employee_id: employeeId } });
}

export interface CheckInput {
  /** Required when the hand-over holds a cash shift; typed as on the drawer count. */
  countedCash?: string;
  /** Every Mobile Money / bank payment of the hand-over: found in the statement or not. */
  found: Record<string, boolean>;
  note?: string;
}

/** Owner/Admin: count, tick off and accept a hand-over, once. */
export function checkHandover(handoverId: string, input: CheckInput): Promise<Handover> {
  const body: Record<string, unknown> = {
    items: Object.entries(input.found).map(([payment_id, found]) => ({ payment_id, found })),
  };
  if (input.countedCash?.trim()) body.counted_cash = input.countedCash.trim();
  if (input.note?.trim()) body.note = input.note.trim();
  return apiRequest(`${MONEY}/handovers/${encodeURIComponent(handoverId)}/check`, { method: "POST", body });
}
