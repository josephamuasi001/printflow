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
