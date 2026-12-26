/**
 * GET /api/v1/dashboard/today (backend/app/api/v1/dashboard.py): the daily
 * overview on the start page. Read-only.
 *
 * The backend decides what each employee gets. Fields this employee may not
 * see (money for operators, collections for open-orders-only staff) arrive
 * as `null`, and the screen leaves those cards out.
 */

import { apiRequest } from "./client";
import type { MoneyCheckWarning } from "./money";
import type { PrintWatchWarning } from "./printWatch";
import type { OrderSource, OrderStatus } from "./orders";

export interface TodayOrder {
  id: string;
  order_number: string;
  customer_name: string | null;
  status: OrderStatus;
  source: OrderSource;
  /** W-series: sent through the online portal. */
  online?: boolean;
  is_urgent: boolean;
  total_pesewas: number | null;
  created_at: string;
}

export type ActivityType = "created" | "accepted" | "status_changed" | "cancelled";

export interface TodayActivity {
  order_id: string;
  order_number: string;
  event_type: ActivityType;
  from_status: OrderStatus | null;
  to_status: OrderStatus | null;
  employee_name: string | null;
  occurred_at: string;
}

export interface TodayPayment {
  order_id: string;
  order_number: string;
  applied_pesewas: number;
  method_label: string;
  occurred_at: string;
}

export interface TodayOverview {
  /** "YYYY-MM-DD" (UTC, which is Ghana time). */
  day: string;
  orders_today: number;
  /** Only the statuses this employee may see. */
  status_counts: Partial<Record<OrderStatus, number>>;
  collected_today: number | null;
  revenue_pesewas: number | null;
  /** Six blocks of `block_hours` hours, from midnight. */
  revenue_blocks: number[] | null;
  block_hours: number;
  payments_today: number | null;
  recent_orders: TodayOrder[];
  activity: TodayActivity[];
  payments: TodayPayment[] | null;
  /** T4: printed but not fully paid; null for people who take no money. */
  printed_unpaid?: PrintedUnpaid[] | null;
  /** V4: prints made outside PrintFlow; null for everyone but the Owner/Admin. */
  print_watch?: PrintWatchWarning | null;
  /** A3: money waiting for the admin's check; null for everyone but the Owner/Admin. */
  money_check?: MoneyCheckWarning | null;
}

export interface PrintedUnpaid {
  order_id: string;
  order_number: string;
  status: string;
  first_printed_at: string;
  total_pesewas: number | null;
  paid_pesewas: number;
  balance_pesewas: number | null;
}

export function getToday(): Promise<TodayOverview> {
  return apiRequest<TodayOverview>("/api/v1/dashboard/today");
}
