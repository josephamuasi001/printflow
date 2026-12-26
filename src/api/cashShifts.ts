import { apiRequest } from "./client";
import type { MoneyState } from "./money";

/** T4: a cash shift. Start by counting the drawer, close by counting it again. */
export interface EmployeeRef {
  id: string;
  full_name: string | null;
}

export interface CashShift {
  id: string;
  employee: EmployeeRef;
  opened_at: string;
  opening_float_pesewas: number;
  opening_float: string;
  cash_taken_pesewas: number;
  cash_taken: string;
  cash_payments: number;
  /** Open: float + cash taken so far. Closed: as worked out at the close. */
  expected_pesewas: number;
  expected: string;
  closed_at: string | null;
  closed_by: EmployeeRef | null;
  counted_pesewas: number | null;
  counted: string | null;
  difference_pesewas: number | null;
  difference: string | null;
  close_note: string | null;
}

const SHIFTS = "/api/v1/cash-shifts";

export async function getCurrentShift(): Promise<CashShift | null> {
  const response = await apiRequest<{ shift: CashShift | null }>(`${SHIFTS}/current`);
  return response.shift;
}

export function startShift(openingFloat: string): Promise<CashShift> {
  return apiRequest(SHIFTS, { method: "POST", body: { opening_float: openingFloat } });
}

export function closeShift(shiftId: string, counted: string, note?: string): Promise<CashShift> {
  const body: Record<string, unknown> = { counted };
  if (note?.trim()) body.note = note.trim();
  return apiRequest(`${SHIFTS}/${encodeURIComponent(shiftId)}/close`, { method: "POST", body });
}

/** Owner/Admin: every shift (``openOnly``: the ones still open). */
export async function listShifts(openOnly = false): Promise<CashShift[]> {
  const response = await apiRequest<{ shifts: CashShift[] }>(`${SHIFTS}${openOnly ? "?open_only=true" : ""}`);
  return response.shifts;
}

// --- Printer counters -----------------------------------------------------------------------------

export interface CounterReading {
  id: string;
  printer_name: string;
  reading: number;
  taken_at: string;
  taken_by: EmployeeRef;
  note: string | null;
  previous_reading: number | null;
  counter_went_up: number | null;
  pages_sent: number | null;
  /** Counter rise minus the pages PrintFlow sent; well above 0 = printed another way. */
  unexplained: number | null;
}

const COUNTERS = "/api/v1/printer-counters";

export async function latestReadings(): Promise<CounterReading[]> {
  return (await apiRequest<{ readings: CounterReading[] }>(`${COUNTERS}/latest`)).readings;
}

export function recordReading(printerName: string, reading: number, note?: string): Promise<CounterReading> {
  const body: Record<string, unknown> = { printer_name: printerName, reading };
  if (note?.trim()) body.note = note.trim();
  return apiRequest(COUNTERS, { method: "POST", body });
}

/** Owner/Admin: readings newest first, each compared with the one before it. */
export async function listReadings(): Promise<CounterReading[]> {
  return (await apiRequest<{ readings: CounterReading[] }>(COUNTERS)).readings;
}

// --- The owner's staff report ---------------------------------------------------------------------

export interface StaffPerson {
  employee: EmployeeRef;
  role: string;
  print_jobs: number;
  pages_sent: number;
  printed_value_pesewas: number;
  reprints: number;
  reprint_pages: number;
  payments: number;
  cash_pesewas: number;
  momo_pesewas: number;
  other_pesewas: number;
  taken_pesewas: number;
  adjustments_added: number;
  adjustments_voided: number;
  orders_cancelled: number;
  orders_rejected: number;
  orders_deleted: number;
  shifts_closed: number;
  shift_difference_pesewas: number;
  /** V4: prints made outside PrintFlow while this person was signed in. */
  outside_prints?: number;
  outside_value_pesewas?: number;
  /** A3: the money they took, by the admin's check. */
  checked_pesewas?: number;
  /** Handed over and not checked yet, or not handed over. */
  awaiting_pesewas?: number;
  not_found_pesewas?: number;
  handovers?: number;
  /** Cash short plus MoMo / bank not found, in the admin's checks. */
  shortfall_pesewas?: number;
  momo_not_found_pesewas?: number;
}

/** V4: a print made outside PrintFlow (no file name here; see Outside prints). */
export interface StaffOutsidePrint {
  at: string;
  print_id: string;
  signed_in: EmployeeRef | null;
  printer_name: string;
  total_pages: number | null;
  colour: "black_white" | "colour" | "mixed" | "unknown";
  estimate_pesewas: number | null;
  /** The Owner/Admin's reason, or null: not explained yet. */
  explanation: "shop_use" | "test_page" | "order" | "other" | null;
}

interface OrderRow {
  at: string;
  employee: EmployeeRef;
  order_id: string;
  order_number: string;
}

export interface StaffReport {
  date_from: string;
  date_to: string;
  people: StaffPerson[];
  /** V4: null when the reader may not see the print watch. */
  outside_prints?: StaffOutsidePrint[] | null;
  reprints: (OrderRow & { pages: number; reason: string })[];
  momo: (OrderRow & { applied_pesewas: number; transaction_id: string | null; money_state?: MoneyState })[];
  called_off: (OrderRow & { what: "cancelled" | "rejected" | "deleted"; reason: string | null })[];
  adjustments: (OrderRow & { kind: string; voided: boolean; reason: string })[];
  shifts: {
    shift_id: string;
    employee: EmployeeRef;
    closed_by: EmployeeRef;
    opened_at: string;
    closed_at: string;
    expected_pesewas: number;
    counted_pesewas: number;
    difference_pesewas: number;
    note: string | null;
  }[];
  printed_unpaid: {
    order_id: string;
    order_number: string;
    status: string;
    first_printed_at: string;
    total_pesewas: number | null;
    paid_pesewas: number;
    balance_pesewas: number | null;
    printed_by: EmployeeRef;
  }[];
}

export function getStaffReport(dateFrom: string, dateTo: string): Promise<StaffReport> {
  const query = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
  return apiRequest(`/api/v1/reports/staff?${query.toString()}`);
}
