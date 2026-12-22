/**
 * Calls to /api/v1/pricing and /api/v1/settings/pricing
 * (backend/app/api/v1/pricing.py and settings.py).
 *
 * Viewing the catalogue, the current price list and calculating need
 * `pricing.view` (Owner/Admin and cashiers). Changing services, drafts,
 * publishing, history and settings need `pricing.manage` (Owner/Admin). The
 * backend checks every request and again inside every change.
 *
 * Money: amounts are SENT as text in cedis ("0.70"), exactly as typed, and
 * the backend converts them. Amounts come BACK as whole pesewas plus the same
 * amount as text. The frontend never calculates prices: it only displays what
 * the backend returns (owner's safeguard).
 */

import { apiRequest } from "./client";

// --- catalogue -------------------------------------------------------------------------

export type Category = "printing" | "scanning" | "typing" | "editing" | "binding" | "lamination" | "banner" | "academic" | "other";
export type PricingMethod = "printing" | "per_unit" | "tiered" | "area" | "package";
export type AddonBasis = "flat" | "per_item" | "per_metre";

export const CATEGORY_OPTIONS: { value: Category; label: string }[] = [
  { value: "printing", label: "Printing" },
  { value: "scanning", label: "Scanning" },
  { value: "typing", label: "Typing" },
  { value: "editing", label: "Editing and proofreading" },
  { value: "binding", label: "Binding" },
  { value: "lamination", label: "Lamination" },
  { value: "banner", label: "Banners" },
  { value: "academic", label: "Academic projects" },
  { value: "other", label: "Other" },
];

export const METHOD_OPTIONS: { value: PricingMethod; label: string; hint: string }[] = [
  { value: "printing", label: "Printing", hint: "Per printed side by paper size and colour, plus a surcharge per sheet for special paper." },
  { value: "per_unit", label: "Per unit", hint: "A rate times a quantity: pages scanned or typed, sheets laminated, hours…" },
  { value: "tiered", label: "By page range", hint: "A price per document that depends on its number of pages (binding)." },
  { value: "area", label: "By size (m²)", hint: "Per square metre, with a minimum billable area (banners)." },
  { value: "package", label: "Package", hint: "One price per named package (academic packages)." },
];

export const BASIS_OPTIONS: { value: AddonBasis; label: string }[] = [
  { value: "flat", label: "Flat fee (once per line)" },
  { value: "per_item", label: "Per item (e.g. eyelets)" },
  { value: "per_metre", label: "Per metre (e.g. hemming)" },
];

export function categoryLabel(value: string): string {
  return CATEGORY_OPTIONS.find((option) => option.value === value)?.label ?? value;
}

export function methodLabel(value: string): string {
  return METHOD_OPTIONS.find((option) => option.value === value)?.label ?? value;
}

export function basisLabel(value: string): string {
  return BASIS_OPTIONS.find((option) => option.value === value)?.label ?? value;
}

/** Option keys the backend creates for printing and package services. */
export const PAPER_SIZE = "paper_size";
export const COLOUR = "colour";
export const PAPER_STOCK = "paper_stock";
export const PACKAGE_OPTION = "package";

export interface ChoiceRecord {
  id: string;
  key: string;
  label: string;
  is_system: boolean;
  sort_order: number;
  archived: boolean;
  is_custom_size: boolean;
  width_mm: number | null;
  height_mm: number | null;
  is_standard: boolean;
  components: string[];
}

export interface OptionRecord {
  id: string;
  key: string;
  label: string;
  is_system: boolean;
  sort_order: number;
  archived: boolean;
  choices: ChoiceRecord[];
}

export interface AddonRecord {
  id: string;
  key: string;
  label: string;
  basis: AddonBasis;
  sort_order: number;
  archived: boolean;
}

export interface ServiceRecord {
  id: string;
  name: string;
  category: Category;
  pricing_method: PricingMethod;
  unit_label: string;
  quantity_decimals: number;
  description: string | null;
  sort_order: number;
  archived: boolean;
  /** Offered on the customer upload portal (Phase 7, portal.manage). */
  portal_visible: boolean;
  options: OptionRecord[];
  addons: AddonRecord[];
}

/** Same limits as backend/app/models/service.py. */
export const LIMITS = {
  nameMax: 100,
  labelMax: 100,
  unitLabelMax: 30,
  descriptionMax: 500,
  noteMax: 500,
  taxNameMax: 60,
  minDimensionMm: 10,
  maxDimensionMm: 5000,
  maxTaxes: 10,
};

const PRICING = "/api/v1/pricing";
const id = encodeURIComponent;

export async function listServices(includeArchived = false, signal?: AbortSignal): Promise<ServiceRecord[]> {
  const result = await apiRequest<{ services: ServiceRecord[] }>(
    `${PRICING}/services${includeArchived ? "?include_archived=true" : ""}`,
    { signal },
  );
  return result.services;
}

export interface StarterSeedResult {
  services_created: number;
  rates_seeded: number;
  status: "draft";
}

export function seedStarterCatalogue(): Promise<StarterSeedResult> {
  return apiRequest(`${PRICING}/starter-catalogue`, { method: "POST" });
}

export function getService(serviceId: string): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services/${id(serviceId)}`);
}

export interface NewService {
  name: string;
  category: Category;
  pricing_method: PricingMethod;
  unit_label: string;
  quantity_decimals: number;
  description: string | null;
}

export function createService(body: NewService): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services`, { method: "POST", body });
}

/** Send only what changed; description: null clears it. */
export function updateService(
  serviceId: string,
  body: Partial<Pick<ServiceRecord, "name" | "category" | "unit_label" | "quantity_decimals" | "description" | "sort_order">>,
): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services/${id(serviceId)}`, { method: "PATCH", body });
}

export function setServiceArchived(serviceId: string, archived: boolean): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services/${id(serviceId)}/${archived ? "archive" : "unarchive"}`, { method: "POST" });
}

export function addOption(serviceId: string, label: string): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services/${id(serviceId)}/options`, { method: "POST", body: { label } });
}

export function updateOption(optionId: string, body: { label?: string; archived?: boolean }): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/options/${id(optionId)}`, { method: "PATCH", body });
}

export interface NewChoice {
  label: string;
  is_custom_size?: boolean;
  width_mm?: number | null;
  height_mm?: number | null;
  is_standard?: boolean;
  components?: string[] | null;
}

export function addChoice(optionId: string, body: NewChoice): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/options/${id(optionId)}/choices`, { method: "POST", body });
}

export function updateChoice(
  choiceId: string,
  body: { label?: string; archived?: boolean; components?: string[] },
): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/choices/${id(choiceId)}`, { method: "PATCH", body });
}

export function addAddon(serviceId: string, body: { label: string; basis: AddonBasis }): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/services/${id(serviceId)}/addons`, { method: "POST", body });
}

export function updateAddon(addonId: string, body: { label?: string; archived?: boolean }): Promise<ServiceRecord> {
  return apiRequest(`${PRICING}/addons/${id(addonId)}`, { method: "PATCH", body });
}

// --- price lists -------------------------------------------------------------------------

export interface RateRecord {
  component: string;
  selector: Record<string, string>;
  addon_key: string | null;
  tier_min: number | null;
  tier_max: number | null;
  amount_pesewas: number;
  amount: string;
}

export interface ServicePrices {
  service_id: string;
  service_name: string;
  pricing_method: PricingMethod;
  service_archived: boolean;
  minimum_charge_pesewas: number;
  minimum_charge: string;
  minimum_area_m2: string;
  rates: RateRecord[];
}

export interface TaxRecord {
  name: string;
  rate_basis_points: number;
  rate_percent: string;
}

export interface PriceList {
  id: string;
  status: "draft" | "published";
  /** null while a draft. */
  version_no: number | null;
  note: string | null;
  /** Increases with every change to a draft; publishing must name it. */
  revision: number;
  based_on_version_id: string | null;
  created_at: string;
  created_by_name: string | null;
  published_at: string | null;
  published_by_name: string | null;
  services: ServicePrices[];
  taxes: TaxRecord[];
}

export interface Problem {
  level: "error" | "warning";
  code: string;
  message: string;
}

export interface Draft extends PriceList {
  can_publish: boolean;
  problems: Problem[];
}

export interface VersionSummary {
  id: string;
  status: "draft" | "published";
  version_no: number | null;
  note: string | null;
  created_at: string;
  published_at: string | null;
  published_by_name: string | null;
  services: number;
  rates: number;
}

const LISTS = `${PRICING}/price-lists`;

export async function listPriceLists(): Promise<VersionSummary[]> {
  return (await apiRequest<{ price_lists: VersionSummary[] }>(LISTS)).price_lists;
}

/** 404 `no_published_price_list` until the first price list is published. */
export function getCurrentPriceList(): Promise<PriceList> {
  return apiRequest(`${LISTS}/current`);
}

export function getPriceList(versionId: string): Promise<PriceList> {
  return apiRequest(`${LISTS}/${id(versionId)}`);
}

/** 404 `not_found` when there is no draft. */
export function getDraft(): Promise<Draft> {
  return apiRequest(`${LISTS}/draft`);
}

/** Starts from a copy of the current published list (or empty). */
export function createDraft(note: string | null): Promise<Draft> {
  return apiRequest(`${LISTS}/draft`, { method: "POST", body: { note } });
}

export function updateDraftNote(note: string | null): Promise<Draft> {
  return apiRequest(`${LISTS}/draft`, { method: "PATCH", body: { note } });
}

export function discardDraft(): Promise<null> {
  return apiRequest(`${LISTS}/draft`, { method: "DELETE" });
}

export interface RateInput {
  component: string;
  selector: Record<string, string>;
  addon_key?: string | null;
  tier_min?: number | null;
  tier_max?: number | null;
  /** Cedis as typed, e.g. "0.70". */
  amount: string;
}

/** Replaces ALL of one service's prices in the draft (an empty list removes it). */
export function setDraftServicePrices(
  serviceId: string,
  body: { rates: RateInput[]; minimum_charge: string; minimum_area_m2?: string | null },
): Promise<Draft> {
  return apiRequest(`${LISTS}/draft/services/${id(serviceId)}`, { method: "PUT", body });
}

export function setDraftTaxes(taxes: { name: string; rate_percent: string }[]): Promise<Draft> {
  return apiRequest(`${LISTS}/draft/taxes`, { method: "PUT", body: { taxes } });
}

/** 409 `draft_changed` if the draft changed after `revision` was loaded. */
export function publishDraft(revision: number): Promise<PriceList> {
  return apiRequest(`${LISTS}/draft/publish`, { method: "POST", body: { revision } });
}

// --- calculation -------------------------------------------------------------------------

export interface CalculationRequest {
  service_id: string;
  selections: Record<string, string>;
  /** Copies, documents, pieces or units, as text ("12" or "1.5"). */
  quantity: string;
  pages?: number | null;
  sides?: "single" | "double" | null;
  width_m?: string | null;
  height_m?: string | null;
  addons: { key: string; quantity: string }[];
  /** K1 some pages in colour: e.g. "1, 3, 7-9". */
  colour_pages?: string | null;
}

export interface ChargeRecord {
  kind: string;
  label: string;
  quantity: string;
  unit: string;
  unit_price_pesewas: number | null;
  amount_pesewas: number;
  amount: string;
  includes: string[];
}

export interface TaxAmount {
  name: string;
  rate_basis_points: number;
  amount_pesewas: number;
  amount: string;
}

export interface Calculation {
  price_list_id: string;
  version_no: number | null;
  is_draft: boolean;
  service_id: string;
  service_name: string;
  charges: ChargeRecord[];
  subtotal_pesewas: number;
  subtotal: string;
  taxes: TaxAmount[];
  total_pesewas: number;
  total: string;
  printed_sides: number | null;
  sheets: number | null;
  area_m2: string | null;
  billable_area_m2: string | null;
}

/** With the current published list, or (Owner/Admin) with the draft. */
export function calculate(body: CalculationRequest, useDraft = false): Promise<Calculation> {
  return apiRequest(useDraft ? `${LISTS}/draft/calculate` : `${PRICING}/calculate`, { method: "POST", body });
}

// --- settings ---------------------------------------------------------------------------------

export interface PricingSettings {
  cashier_discount_limit_basis_points: number;
  cashier_discount_limit_percent: string;
}

export function getPricingSettings(): Promise<PricingSettings> {
  return apiRequest("/api/v1/settings/pricing");
}

export function setCashierDiscountLimit(percent: string): Promise<PricingSettings> {
  return apiRequest("/api/v1/settings/pricing", { method: "PUT", body: { cashier_discount_limit_percent: percent } });
}
