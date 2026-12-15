/**
 * Which prices a service needs, laid out as rows for the draft price editor.
 *
 * This mirrors the structure rules in backend/app/services/pricing/engine.py
 * (COMPONENTS and rate_problems) only to SHOW the right empty boxes. It does
 * no arithmetic: amounts stay as typed text and the backend validates and
 * stores them. If the two ever disagree, the backend's answer wins and is
 * shown to the user.
 *
 * A box left empty means "not offered" (for example A2 colour until the owner
 * prices it): no price is sent for it.
 */

import {
  COLOUR,
  PAPER_SIZE,
  PAPER_STOCK,
  type ChoiceRecord,
  type OptionRecord,
  type RateInput,
  type RateRecord,
  type ServicePrices,
  type ServiceRecord,
} from "../../../api/pricing";

export interface GridRow {
  /** Stable identity: component|selector|addon (tiers are kept per group). */
  key: string;
  component: string;
  selector: Record<string, string>;
  addonKey: string | null;
  /** "A4 · Colour" */
  label: string;
  /** Saved amount as text ("0.70"), or "" for not offered. */
  amount: string;
}

export interface Tier {
  id: number;
  min: string;
  /** "" = no upper limit. */
  max: string;
  amount: string;
}

export interface TierGroup {
  key: string;
  selector: Record<string, string>;
  label: string;
  tiers: Tier[];
}

export interface GridSection {
  component: string;
  title: string;
  /** "per printed side", "per m²"… */
  unit: string;
  hint?: string;
  rows: GridRow[];
}

export interface Grid {
  sections: GridSection[];
  /** Tiered services only: page ranges per combination of choices. */
  tierGroups: TierGroup[];
  /** Saved prices that no longer fit the service (archived choices or extras). */
  stale: RateRecord[];
  minimumCharge: string;
  /** Area services only (square metres as text). */
  minimumArea: string;
  /** True when this service had no prices in the draft yet. */
  isNew: boolean;
}

/** Owner's decision: banners have a 0.5 m² minimum. Pre-filled, editable. */
export const DEFAULT_MINIMUM_AREA_M2 = "0.5";

let nextTierId = 1;
export function newTier(min = "", max = "", amount = ""): Tier {
  return { id: nextTierId++, min, max, amount };
}

function selectorKey(selector: Record<string, string>): string {
  return Object.keys(selector)
    .sort()
    .map((key) => `${key}=${selector[key]}`)
    .join("&");
}

export function rateKey(component: string, selector: Record<string, string>, addonKey: string | null = null): string {
  return `${component}|${selectorKey(selector)}|${addonKey ?? ""}`;
}

const activeOptions = (service: ServiceRecord) => service.options.filter((option) => !option.archived);
const activeChoices = (option: OptionRecord | undefined) => (option ? option.choices.filter((choice) => !choice.archived) : []);
const optionByKey = (service: ServiceRecord, key: string) => service.options.find((option) => option.key === key);

/** Every combination of the active choices of the given options. */
function combinations(
  service: ServiceRecord,
  keys: string[],
  keep: (optionKey: string, choice: ChoiceRecord) => boolean = () => true,
): { selector: Record<string, string>; label: string }[] {
  let result: { selector: Record<string, string>; labels: string[] }[] = [{ selector: {}, labels: [] }];
  for (const key of keys) {
    const choices = activeChoices(optionByKey(service, key)).filter((choice) => keep(key, choice));
    result = result.flatMap((partial) =>
      choices.map((choice) => ({ selector: { ...partial.selector, [key]: choice.key }, labels: [...partial.labels, choice.label] })),
    );
  }
  return result.map((entry) => ({ selector: entry.selector, label: entry.labels.join(" · ") || service.name }));
}

const isCustom = (key: string, choice: ChoiceRecord) => key === PAPER_SIZE && choice.is_custom_size;
const isStandardStock = (key: string, choice: ChoiceRecord) => key === PAPER_STOCK && choice.is_standard;

interface SectionPlan {
  component: string;
  title: string;
  unit: string;
  hint?: string;
  combos: { selector: Record<string, string>; label: string }[];
}

function plans(service: ServiceRecord): SectionPlan[] {
  const allKeys = activeOptions(service).map((option) => option.key);
  const unit = service.unit_label;
  switch (service.pricing_method) {
    case "printing": {
      const hasCustom = activeChoices(optionByKey(service, PAPER_SIZE)).some((choice) => choice.is_custom_size);
      const sections: SectionPlan[] = [
        {
          component: "side_rate",
          title: "Price per printed side",
          unit: "per side",
          hint: "By paper size and colour. 5 pages double-sided are 5 printed sides.",
          combos: combinations(service, [PAPER_SIZE, COLOUR], (key, choice) => !isCustom(key, choice)),
        },
        {
          component: "sheet_surcharge",
          title: "Special paper surcharge",
          unit: "per sheet",
          hint: "Added per physical sheet for papers other than the standard one (bond has no surcharge).",
          combos: combinations(
            service,
            [PAPER_SIZE, PAPER_STOCK],
            (key, choice) => !isCustom(key, choice) && !isStandardStock(key, choice),
          ),
        },
      ];
      if (hasCustom) {
        sections.push(
          {
            component: "custom_side_rate_m2",
            title: "Custom sizes: price per side",
            unit: "per m² per side",
            hint: "Custom paper sizes are priced by their area.",
            combos: combinations(service, [COLOUR]),
          },
          {
            component: "custom_sheet_surcharge_m2",
            title: "Custom sizes: special paper surcharge",
            unit: "per m² per sheet",
            combos: combinations(service, [PAPER_STOCK], (key, choice) => !isStandardStock(key, choice)),
          },
        );
      }
      return sections;
    }
    case "per_unit":
      return [{ component: "unit_rate", title: "Price", unit: `per ${unit}`, combos: combinations(service, allKeys) }];
    case "area":
      return [
        {
          component: "area_rate_m2",
          title: "Price per square metre",
          unit: "per m²",
          hint: "Charged on the larger of the real area and the minimum billable area.",
          combos: combinations(service, allKeys),
        },
      ];
    case "package":
      return [{ component: "package_price", title: "Package prices", unit: "per package", combos: combinations(service, allKeys) }];
    case "tiered":
      return []; // page ranges: see tierGroups
  }
}

/** Build the editor's rows from the service and its prices in the draft (if any). */
export function buildGrid(service: ServiceRecord, saved: ServicePrices | undefined): Grid {
  const savedRates = saved?.rates ?? [];
  const byKey = new Map(savedRates.map((rate) => [rateKey(rate.component, rate.selector, rate.addon_key), rate]));
  const used = new Set<RateRecord>();

  const sections: GridSection[] = plans(service).map((plan) => ({
    component: plan.component,
    title: plan.title,
    unit: plan.unit,
    hint: plan.hint,
    rows: plan.combos.map(({ selector, label }) => {
      const key = rateKey(plan.component, selector);
      const rate = byKey.get(key);
      if (rate) used.add(rate);
      return { key, component: plan.component, selector, addonKey: null, label, amount: rate?.amount ?? "" };
    }),
  }));

  const addons = service.addons.filter((addon) => !addon.archived);
  if (addons.length > 0) {
    sections.push({
      component: "addon",
      title: "Extras",
      unit: "",
      rows: addons.map((addon) => {
        const key = rateKey("addon", {}, addon.key);
        const rate = byKey.get(key);
        if (rate) used.add(rate);
        const unit = addon.basis === "flat" ? "flat fee" : addon.basis === "per_item" ? "per item" : "per metre";
        return { key, component: "addon", selector: {}, addonKey: addon.key, label: `${addon.label} (${unit})`, amount: rate?.amount ?? "" };
      }),
    });
  }

  const tierGroups: TierGroup[] = [];
  if (service.pricing_method === "tiered") {
    const allKeys = activeOptions(service).map((option) => option.key);
    for (const { selector, label } of combinations(service, allKeys)) {
      const key = rateKey("tier_rate", selector);
      const tiers = savedRates
        .filter((rate) => rate.component === "tier_rate" && rateKey(rate.component, rate.selector) === key)
        .sort((a, b) => (a.tier_min ?? 0) - (b.tier_min ?? 0));
      tiers.forEach((rate) => used.add(rate));
      tierGroups.push({
        key,
        selector,
        label,
        tiers: tiers.map((rate) => newTier(String(rate.tier_min ?? ""), rate.tier_max === null ? "" : String(rate.tier_max), rate.amount)),
      });
    }
  }

  return {
    sections,
    tierGroups,
    stale: savedRates.filter((rate) => !used.has(rate)),
    minimumCharge: saved?.minimum_charge ?? "0.00",
    minimumArea: saved ? saved.minimum_area_m2 : service.pricing_method === "area" ? DEFAULT_MINIMUM_AREA_M2 : "0",
    isNew: saved === undefined,
  };
}

/**
 * The prices to send. Empty boxes are left out (not offered). Prices tied to
 * archived choices are dropped: the backend would refuse them anyway.
 * Returns an error message instead when a page range is incomplete.
 */
export function gridToRates(grid: Grid): RateInput[] | string {
  const rates: RateInput[] = [];
  for (const section of grid.sections) {
    for (const row of section.rows) {
      const amount = row.amount.trim();
      if (!amount) continue;
      rates.push({ component: row.component, selector: row.selector, addon_key: row.addonKey, amount });
    }
  }
  for (const group of grid.tierGroups) {
    for (const tier of group.tiers) {
      const [min, max, amount] = [tier.min.trim(), tier.max.trim(), tier.amount.trim()];
      if (!min && !max && !amount) continue;
      if (!/^\d+$/.test(min)) return `${group.label}: each page range needs its first page count (a whole number).`;
      if (max && !/^\d+$/.test(max)) return `${group.label}: the last page count must be a whole number, or empty for "and more".`;
      if (!amount) return `${group.label}: enter a price for pages ${min}${max ? `-${max}` : "+"}, or remove the range.`;
      rates.push({
        component: "tier_rate",
        selector: group.selector,
        tier_min: Number(min),
        tier_max: max ? Number(max) : null,
        amount,
      });
    }
  }
  return rates;
}

/** "Pages 1-50", "Pages 101+" */
export function tierLabel(min: number | null, max: number | null): string {
  return max === null ? `Pages ${min ?? 1}+` : `Pages ${min ?? 1}-${max}`;
}

/** Labels for a saved rate, using the service's options (for read-only views). */
export function describeRate(service: ServiceRecord | undefined, rate: RateRecord): string {
  const parts: string[] = [];
  for (const [optionKey, choiceKey] of orderedSelector(service, rate.selector)) {
    const option = service?.options.find((candidate) => candidate.key === optionKey);
    const choice = option?.choices.find((candidate) => candidate.key === choiceKey);
    parts.push(choice ? choice.label + (choice.archived ? " (archived)" : "") : choiceKey);
  }
  if (rate.addon_key) {
    const addon = service?.addons.find((candidate) => candidate.key === rate.addon_key);
    parts.push(addon ? addon.label + (addon.archived ? " (archived)" : "") : rate.addon_key);
  }
  if (rate.component === "tier_rate") parts.push(tierLabel(rate.tier_min, rate.tier_max));
  return parts.join(" · ") || service?.name || "";
}

/** The selector's entries in the service's option order (paper size before colour), unknown keys last. */
function orderedSelector(service: ServiceRecord | undefined, selector: Record<string, string>): [string, string][] {
  const position = (key: string) => {
    const index = service?.options.findIndex((option) => option.key === key) ?? -1;
    return index === -1 ? Number.MAX_SAFE_INTEGER : index;
  };
  return Object.entries(selector).sort(([a], [b]) => position(a) - position(b) || a.localeCompare(b));
}

/** Orders saved rates like the editor shows them: by option and choice order, then extras and page ranges. */
export function compareRates(service: ServiceRecord | undefined, a: RateRecord, b: RateRecord): number {
  const keyOf = (rate: RateRecord): number[] => {
    const key = orderedSelector(service, rate.selector).map(([optionKey, choiceKey]) => {
      const choices = service?.options.find((option) => option.key === optionKey)?.choices ?? [];
      const index = choices.findIndex((choice) => choice.key === choiceKey);
      return index === -1 ? Number.MAX_SAFE_INTEGER : index;
    });
    const addonIndex = rate.addon_key ? (service?.addons.findIndex((addon) => addon.key === rate.addon_key) ?? -1) : 0;
    key.push(addonIndex === -1 ? Number.MAX_SAFE_INTEGER : addonIndex, rate.tier_min ?? 0);
    return key;
  };
  const [left, right] = [keyOf(a), keyOf(b)];
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const difference = (left[i] ?? -1) - (right[i] ?? -1);
    if (difference !== 0) return difference;
  }
  return 0;
}

/** Display order of the price kinds (as in the editor). */
export const COMPONENT_ORDER = [
  "side_rate",
  "sheet_surcharge",
  "custom_side_rate_m2",
  "custom_sheet_surcharge_m2",
  "unit_rate",
  "tier_rate",
  "area_rate_m2",
  "package_price",
  "addon",
];

export const COMPONENT_LABELS: Record<string, string> = {
  side_rate: "Per printed side",
  sheet_surcharge: "Special paper, per sheet",
  custom_side_rate_m2: "Custom size, per m² per side",
  custom_sheet_surcharge_m2: "Custom size special paper, per m² per sheet",
  unit_rate: "Per unit",
  tier_rate: "Per document, by pages",
  area_rate_m2: "Per m²",
  package_price: "Package",
  addon: "Extra",
};
