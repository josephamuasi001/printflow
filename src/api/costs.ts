import { apiRequest } from "./client";
import type { PricingMethod, RateInput } from "./pricing";

export interface CostRate {
  component: string;
  selector: Record<string, string>;
  addon_key: string | null;
  tier_min: number | null;
  tier_max: number | null;
  amount_pesewas: number;
  amount: string;
}

export interface ServiceCosts {
  service_id: string;
  service_name: string;
  pricing_method: PricingMethod;
  service_archived: boolean;
  minimum_charge_pesewas: number;
  minimum_charge: string;
  minimum_area_m2: string;
  rates: CostRate[];
}

export interface CostList {
  id: string;
  status: "draft" | "published";
  version_no: number | null;
  note: string | null;
  revision: number;
  based_on_version_id: string | null;
  created_at: string;
  created_by_name: string | null;
  published_at: string | null;
  published_by_name: string | null;
  services: ServiceCosts[];
}

export interface CostProblem {
  level: "error" | "warning";
  code: string;
  message: string;
}

export interface CostDraft extends CostList {
  can_publish: boolean;
  problems: CostProblem[];
}

const COST_LISTS = "/api/v1/cost-lists";
const encode = encodeURIComponent;

export async function listCostLists(): Promise<CostList[]> {
  return (await apiRequest<{ cost_lists: CostList[] }>(COST_LISTS)).cost_lists;
}

export function getCurrentCostList(): Promise<CostList> {
  return apiRequest(`${COST_LISTS}/current`);
}

export function getDraftCostList(): Promise<CostDraft> {
  return apiRequest(`${COST_LISTS}/draft`);
}

export function createCostDraft(note: string | null): Promise<CostDraft> {
  return apiRequest(`${COST_LISTS}/draft`, { method: "POST", body: { note } });
}

export function discardCostDraft(): Promise<null> {
  return apiRequest(`${COST_LISTS}/draft`, { method: "DELETE" });
}

export function setDraftServiceCosts(
  serviceId: string,
  body: { rates: RateInput[]; minimum_charge: string; minimum_area_m2: string | null },
): Promise<CostDraft> {
  return apiRequest(`${COST_LISTS}/draft/services/${encode(serviceId)}`, { method: "PUT", body });
}

export function publishCostDraft(revision: number): Promise<CostList> {
  return apiRequest(`${COST_LISTS}/draft/publish`, { method: "POST", body: { revision } });
}

export interface OrderProfitRow {
  order_id: string;
  order_number: string;
  status: string;
  created_at: string;
  revenue_pesewas: number | null;
  direct_cost_pesewas: number | null;
  gross_profit_pesewas: number | null;
  uncosted_lines: number;
}

export interface OrderProfitReport {
  date_from: string;
  date_to: string;
  orders: OrderProfitRow[];
  revenue_pesewas: number;
  costed_revenue_pesewas: number;
  direct_cost_pesewas: number;
  gross_profit_pesewas: number;
  costed_orders: number;
  uncosted_orders: number;
  cancelled_orders: number;
}

export interface CashReportRow {
  payment_date: string;
  method: string;
  received_pesewas: number;
  change_pesewas: number;
  applied_pesewas: number;
  cancelled_order_applied_pesewas: number;
}

export interface CashReport {
  date_from: string;
  date_to: string;
  rows: CashReportRow[];
  received_pesewas: number;
  change_pesewas: number;
  applied_pesewas: number;
  cancelled_order_applied_pesewas: number;
}

function reportQuery(dateFrom: string, dateTo: string): string {
  const query = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
  return query.toString();
}

export function getOrderProfitReport(dateFrom: string, dateTo: string): Promise<OrderProfitReport> {
  return apiRequest(`/api/v1/reports/orders?${reportQuery(dateFrom, dateTo)}`);
}

export function getCashReport(dateFrom: string, dateTo: string): Promise<CashReport> {
  return apiRequest(`/api/v1/reports/cash?${reportQuery(dateFrom, dateTo)}`);
}

