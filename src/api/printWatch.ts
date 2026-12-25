/**
 * The print watch (V-series): prints made on this PC outside PrintFlow.
 *
 * Owner/Admin only (`print_watch.view`, `print_watch.explain`): the list
 * holds customers' file names. The one-time Windows setup runs from the
 * desktop app behind Windows' administrator prompt (`print_watch_setup`).
 */

import { invoke } from "@tauri-apps/api/core";

import { apiRequest } from "./client";

export interface WatchStatus {
  /** PrintFlow's watch wrote its heartbeat in the last few minutes. */
  watching: boolean;
  last_seen_at: string | null;
  /** null: the watch has never run on this PC. */
  stopped_normally: boolean | null;
  set_up_at: string | null;
  /** null: the Windows print log could not be read. */
  windows_log_on: boolean | null;
  kept_printers: string[];
}

export interface DaySummary {
  day: string;
  outside: number;
  unexplained: number;
  unexplained_pesewas: number;
  problems: number;
}

export interface WatchSummary {
  status: WatchStatus;
  unexplained: number;
  unexplained_pesewas: number;
  problems_7_days: number;
  days: DaySummary[];
}

export type ExplanationReason = "shop_use" | "test_page" | "order" | "other";

export const REASON_LABELS: Record<ExplanationReason, string> = {
  shop_use: "The shop's own use",
  test_page: "Test or cleaning page",
  order: "Part of an order",
  other: "Something else",
};

export interface Explanation {
  reason: ExplanationReason;
  reason_label: string;
  order_id: string | null;
  order_number: string | null;
  note: string | null;
  explained_by: { id: string; full_name: string | null };
  explained_at: string;
}

export type WatchColour = "black_white" | "colour" | "mixed" | "unknown";

export interface OutsidePrint {
  id: string;
  printed_at: string;
  recorded_at: string;
  /** "watch": seen in the queue; "windows_log": read later from Windows' own log. */
  source: "watch" | "windows_log";
  outcome: "printed" | "cancelled";
  document_name: string | null;
  printer_name: string;
  windows_user: string | null;
  machine: string | null;
  pages: number | null;
  copies: number | null;
  total_pages: number | null;
  sides: "single" | "double" | null;
  paper: string | null;
  colour: WatchColour;
  colour_pages: number | null;
  colour_source: "settings" | "driver" | "pages" | "none";
  signed_in: { id: string; full_name: string | null } | null;
  estimate_pesewas: number | null;
  estimate_note: string | null;
  explanation: Explanation | null;
}

export interface DayTotals {
  outside: number;
  cancelled: number;
  pages: number;
  estimate_pesewas: number;
  not_priced: number;
  explained: number;
  unexplained: number;
  unexplained_pesewas: number;
  printflow: number;
}

export interface WatchEvent {
  id: string;
  at: string;
  kind: string;
  problem: boolean;
  printer_name: string | null;
  started_at: string | null;
  ended_at: string | null;
  detail: string | null;
}

export interface WatchDay {
  day: string;
  prints: OutsidePrint[];
  totals: DayTotals;
  events: WatchEvent[];
}

export interface PrintWatchWarning {
  watching: boolean;
  set_up: boolean;
  unexplained: number;
  unexplained_pesewas: number;
  outside_today: number;
  problems_today: number;
}

export function getWatchSummary(signal?: AbortSignal): Promise<WatchSummary> {
  return apiRequest<WatchSummary>("/api/v1/print-watch/summary", { signal });
}

export function getWatchDay(day: string, signal?: AbortSignal): Promise<WatchDay> {
  return apiRequest<WatchDay>(`/api/v1/print-watch/days/${encodeURIComponent(day)}`, { signal });
}

export function explainPrint(
  printId: string,
  body: { reason: ExplanationReason; order_number?: string; note?: string },
): Promise<OutsidePrint> {
  return apiRequest<OutsidePrint>(`/api/v1/print-watch/prints/${encodeURIComponent(printId)}/explanation`, {
    method: "POST",
    body,
  });
}

export function checkWatchNow(): Promise<{ checked: boolean; status: WatchStatus }> {
  return apiRequest<{ checked: boolean; status: WatchStatus }>("/api/v1/print-watch/check-now", { method: "POST" });
}

/** "done", "doneWithProblems" or "declined" (the Windows prompt was refused). */
export type SetupOutcome = "done" | "doneWithProblems" | "declined";

/** Windows' administrator prompt, then the one-time setup (desktop app only). */
export function runWindowsSetup(): Promise<SetupOutcome> {
  return invoke<SetupOutcome>("print_watch_setup");
}
