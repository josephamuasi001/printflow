import { useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import type { LinePrice, LinePricingInput } from "../../../api/orders";
import { calculate, type Calculation, type ServiceRecord } from "../../../api/pricing";
import type { ErrorView } from "../../../components/Form";
import { formatPesewas } from "../../../utils/money";

/**
 * The price choices of one order line, as typed (numbers kept as text while
 * typing). `serviceId` "" means the line is not priced (allowed: decision 18).
 *
 * The screen never calculates a price: while staff type, it asks the backend
 * for an ESTIMATE (POST /pricing/calculate) and shows the answer. When the
 * order is saved, the backend prices the line again and stores that price.
 */
export interface PricingDraft {
  serviceId: string;
  selections: Record<string, string>;
  pages: string;
  sides: "single" | "double";
  width: string;
  height: string;
  /** Per-unit services only. */
  quantity: string;
  /** Extra key -> quantity as text ("" = not wanted; "1" for flat fees). */
  extras: Record<string, string>;
  /** K1 some pages in colour: the pages as typed ("1, 3, 7-9"); null = every page has the chosen colour. */
  colourPages: string | null;
  /** O1 (printing): "" = Automatic (each page as the file has it). Free. */
  orientation: "" | "portrait" | "landscape";
}

export function emptyPricing(): PricingDraft {
  return { serviceId: "", selections: {}, pages: "", sides: "single", width: "", height: "", quantity: "", extras: {}, colourPages: null, orientation: "" };
}

/** The colour list's extra entry (screen only): sent as colour "colour" plus the pages. */
const SOME_PAGES = "__some_pages";
const COLOUR = "colour";
const BLACK_WHITE = "black_white";

/** Printing services with both colours can mix them page by page. */
function canMix(service: ServiceRecord, optionKey: string, choices: { key: string }[]): boolean {
  return (
    service.pricing_method === "printing" &&
    optionKey === COLOUR &&
    choices.some((choice) => choice.key === COLOUR) &&
    choices.some((choice) => choice.key === BLACK_WHITE)
  );
}

function activeOptions(service: ServiceRecord) {
  return service.options
    .filter((option) => !option.archived)
    .map((option) => ({ ...option, choices: option.choices.filter((choice) => !choice.archived) }))
    .filter((option) => option.choices.length > 0);
}

/** A fresh draft for a service: the first choice of every option pre-selected. */
export function pricingFor(service: ServiceRecord): PricingDraft {
  return {
    ...emptyPricing(),
    serviceId: service.id,
    selections: Object.fromEntries(activeOptions(service).map((option) => [option.key, option.choices[0].key])),
  };
}

/** The draft of a line that is already priced (to correct it). */
export function pricingFromLine(price: LinePrice): PricingDraft {
  const inputs = price.inputs;
  return {
    serviceId: inputs.service_id,
    selections: { ...inputs.selections },
    pages: inputs.pages === null ? "" : String(inputs.pages),
    sides: inputs.sides ?? "single",
    width: inputs.width_m ?? "",
    height: inputs.height_m ?? "",
    quantity: inputs.quantity ?? "",
    extras: Object.fromEntries(inputs.addons.map((addon) => [addon.key, addon.quantity])),
    colourPages: inputs.colour_pages ? inputs.colour_pages.split(",").join(", ") : null,
    orientation: inputs.orientation ?? "",
  };
}

const WHOLE = /^\d+$/;

/**
 * What to send for the line, or a message saying what is missing. Only the
 * shape is checked here (a whole page count, something typed for sizes); the
 * backend checks every rule again and explains anything else.
 */
export function toPricingInput(draft: PricingDraft, service: ServiceRecord, label: string, pagesFromFile = false): LinePricingInput | string {
  const method = service.pricing_method;
  const input: LinePricingInput = { service_id: service.id, selections: draft.selections, addons: [] };
  // T3: a line made from a file gets its pages from the file (counted by the backend).
  if ((method === "printing" || method === "tiered") && !pagesFromFile) {
    if (!WHOLE.test(draft.pages.trim()) || Number(draft.pages.trim()) < 1) return `${label}: enter the number of pages (a whole number).`;
    input.pages = Number(draft.pages.trim());
  }
  if (method === "printing") input.sides = draft.sides;
  if (method === "printing" && draft.orientation) input.orientation = draft.orientation;
  if (method === "printing" && draft.colourPages !== null) {
    // The backend checks the pages against the page count.
    if (!draft.colourPages.trim()) return `${label}: type the pages to print in colour (for example 1, 3, 7-9).`;
    input.colour_pages = draft.colourPages.trim();
  }
  if (method === "area") {
    if (!draft.width.trim() || !draft.height.trim()) return `${label}: enter the width and height in metres.`;
    input.width_m = draft.width.trim();
    input.height_m = draft.height.trim();
  }
  if (method === "per_unit") {
    if (!draft.quantity.trim()) return `${label}: enter the quantity (${service.unit_label}).`;
    input.quantity = draft.quantity.trim();
  }
  input.addons = service.addons
    .filter((addon) => !addon.archived || draft.extras[addon.key])
    .map((addon) => ({ key: addon.key, quantity: (draft.extras[addon.key] ?? "").trim() }))
    .filter((addon) => addon.quantity !== "");
  return input;
}

/** The same choices as an estimate request (other methods count the line's copies). */
function estimateRequest(input: LinePricingInput, copies: string) {
  return {
    service_id: input.service_id,
    selections: input.selections,
    quantity: input.quantity ?? copies.trim(),
    pages: input.pages ?? null,
    sides: input.sides ?? null,
    width_m: input.width_m ?? null,
    height_m: input.height_m ?? null,
    addons: input.addons,
    colour_pages: input.colour_pages ?? null,
  };
}

const ESTIMATE_DELAY_MS = 400;

type Estimate =
  | { kind: "none" }
  | { kind: "incomplete"; message: string }
  | { kind: "loading" }
  | { kind: "ok"; result: Calculation }
  | { kind: "problem"; message: string };

interface Props {
  idPrefix: string;
  /** The catalogue, archived services included (only offered to a line already using one). */
  services: ServiceRecord[];
  draft: PricingDraft;
  onChange: (draft: PricingDraft) => void;
  /** The line's copies as typed (used by every method except per unit). */
  copies: string;
  /** false for lines already priced: they cannot go back to "no price". */
  allowUnpriced: boolean;
  /** Correcting a priced line on the same service keeps its original price list. */
  originalVersionNo?: number | null;
  explain: (error: unknown) => ErrorView;
  /** The backend's estimate (pesewas), or null when there is none. */
  onEstimate?: (subtotalPesewas: number | null) => void;
  /** T3: the line is made from a file: its pages are counted by the backend, never typed. */
  pagesFromFile?: boolean;
}

/** Service, its options, pages/size/quantity, extras, and the backend's estimate. */
export function LinePricingFields({ idPrefix, services, draft, onChange, copies, allowUnpriced, originalVersionNo, explain, onEstimate, pagesFromFile = false }: Props) {
  const service = services.find((candidate) => candidate.id === draft.serviceId);
  const [estimate, setEstimate] = useState<Estimate>({ kind: "none" });

  const built = service ? toPricingInput(draft, service, "This line", pagesFromFile) : null;
  // T3: no estimate before the backend has counted the file's pages.
  const request = built && typeof built !== "string" && !pagesFromFile ? estimateRequest(built, copies) : null;
  const requestKey = request ? JSON.stringify(request) : "";
  const incomplete = typeof built === "string" ? built : null;

  useEffect(() => {
    if (!requestKey) {
      setEstimate(incomplete ? { kind: "incomplete", message: incomplete } : { kind: "none" });
      onEstimate?.(null);
      return;
    }
    setEstimate({ kind: "loading" });
    let active = true;
    const timer = window.setTimeout(() => {
      calculate(JSON.parse(requestKey)).then(
        (result) => {
          if (!active) return;
          setEstimate({ kind: "ok", result });
          onEstimate?.(result.subtotal_pesewas);
        },
        (error: unknown) => {
          if (!active) return;
          const message =
            error instanceof ApiError && error.code === "no_published_price_list"
              ? "No price list has been published yet, so this line cannot be priced."
              : explain(error).message;
          setEstimate({ kind: "problem", message });
          onEstimate?.(null);
        },
      );
    }, ESTIMATE_DELAY_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
    // Re-run only when the request itself changes (callbacks are not compared).
  }, [requestKey, incomplete]);

  // Archived services are offered only to the line that already uses one.
  const serviceOptions = services.filter((candidate) => !candidate.archived || candidate.id === draft.serviceId).map((candidate) => ({
    value: candidate.id,
    label: candidate.name + (candidate.archived ? " (archived)" : ""),
  }));

  return (
    <div className="line-pricing">
      <div className="field line-pricing__service">
        <label htmlFor={`${idPrefix}_service`}>Service</label>
        <select
          id={`${idPrefix}_service`}
          value={draft.serviceId}
          onChange={(event) => {
            const next = services.find((candidate) => candidate.id === event.target.value);
            onChange(next ? pricingFor(next) : emptyPricing());
          }}
        >
          {allowUnpriced && <option value="">No service (not priced)</option>}
          {serviceOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>

      {service && (
        <div className="line-pricing__choices">
          {activeOptions(service).map((option) => {
            const mix = canMix(service, option.key, option.choices);
            const mixed = mix && draft.colourPages !== null;
            return (
              <div className="field" key={option.key}>
                <label htmlFor={`${idPrefix}_option_${option.key}`}>{option.label}</label>
                <select
                  id={`${idPrefix}_option_${option.key}`}
                  value={mixed ? SOME_PAGES : (draft.selections[option.key] ?? "")}
                  onChange={(event) => {
                    const value = event.target.value;
                    if (mix && value === SOME_PAGES) {
                      onChange({ ...draft, selections: { ...draft.selections, [option.key]: COLOUR }, colourPages: draft.colourPages ?? "" });
                    } else {
                      onChange({
                        ...draft,
                        selections: { ...draft.selections, [option.key]: value },
                        colourPages: option.key === COLOUR ? null : draft.colourPages,
                      });
                    }
                  }}
                >
                  {!mixed && !option.choices.some((choice) => choice.key === draft.selections[option.key]) && (
                    <option value={draft.selections[option.key] ?? ""}>Choose…</option>
                  )}
                  {option.choices.map((choice) => (
                    <option key={choice.key} value={choice.key}>
                      {choice.label}
                    </option>
                  ))}
                  {mix && <option value={SOME_PAGES}>Some pages in colour</option>}
                </select>
              </div>
            );
          })}
          {service.pricing_method === "printing" && draft.colourPages !== null && (
            <div className="field">
              <label htmlFor={`${idPrefix}_colour_pages`}>Colour pages (the rest black and white)</label>
              <input
                id={`${idPrefix}_colour_pages`}
                value={draft.colourPages}
                onChange={(event) => onChange({ ...draft, colourPages: event.target.value })}
                maxLength={300}
                autoComplete="off"
                placeholder="e.g. 1, 3, 7-9"
              />
            </div>
          )}
          {(service.pricing_method === "printing" || service.pricing_method === "tiered") && pagesFromFile && (
            <p className="field field--short line-pricing__from-file muted">Pages: counted from the file. The price is shown once the order is saved.</p>
          )}
          {(service.pricing_method === "printing" || service.pricing_method === "tiered") && !pagesFromFile && (
            <div className="field field--short">
              <label htmlFor={`${idPrefix}_pages`}>{service.pricing_method === "printing" ? "Pages per copy" : "Pages per document"}</label>
              <input
                id={`${idPrefix}_pages`}
                inputMode="numeric"
                value={draft.pages}
                onChange={(event) => onChange({ ...draft, pages: event.target.value })}
                maxLength={6}
                autoComplete="off"
              />
            </div>
          )}
          {service.pricing_method === "printing" && (
            <div className="field">
              <label htmlFor={`${idPrefix}_sides`}>Sides</label>
              <select
                id={`${idPrefix}_sides`}
                value={draft.sides}
                onChange={(event) => onChange({ ...draft, sides: event.target.value as "single" | "double" })}
              >
                <option value="single">Single-sided</option>
                <option value="double">Double-sided</option>
              </select>
            </div>
          )}
          {service.pricing_method === "printing" && (
            <div className="field">
              <label htmlFor={`${idPrefix}_orientation`}>Orientation</label>
              <select
                id={`${idPrefix}_orientation`}
                value={draft.orientation}
                onChange={(event) => onChange({ ...draft, orientation: event.target.value as PricingDraft["orientation"] })}
              >
                <option value="">Automatic (as the file is)</option>
                <option value="portrait">Portrait</option>
                <option value="landscape">Landscape</option>
              </select>
            </div>
          )}
          {service.pricing_method === "area" && (
            <>
              <div className="field field--short">
                <label htmlFor={`${idPrefix}_width`}>Width (m)</label>
                <input id={`${idPrefix}_width`} inputMode="decimal" value={draft.width} onChange={(event) => onChange({ ...draft, width: event.target.value })} maxLength={8} autoComplete="off" />
              </div>
              <div className="field field--short">
                <label htmlFor={`${idPrefix}_height`}>Height (m)</label>
                <input id={`${idPrefix}_height`} inputMode="decimal" value={draft.height} onChange={(event) => onChange({ ...draft, height: event.target.value })} maxLength={8} autoComplete="off" />
              </div>
            </>
          )}
          {service.pricing_method === "per_unit" && (
            <div className="field field--short">
              <label htmlFor={`${idPrefix}_quantity`}>Quantity ({service.unit_label})</label>
              <input
                id={`${idPrefix}_quantity`}
                inputMode="decimal"
                value={draft.quantity}
                onChange={(event) => onChange({ ...draft, quantity: event.target.value })}
                maxLength={10}
                autoComplete="off"
              />
            </div>
          )}
          {service.addons
            .filter((addon) => !addon.archived)
            .map((addon) =>
              addon.basis === "flat" ? (
                <label className="checkbox line-pricing__extra" key={addon.key}>
                  <input
                    id={`${idPrefix}_addon_${addon.key}`}
                    type="checkbox"
                    checked={draft.extras[addon.key] === "1"}
                    onChange={(event) => onChange({ ...draft, extras: { ...draft.extras, [addon.key]: event.target.checked ? "1" : "" } })}
                  />
                  {addon.label}
                </label>
              ) : (
                <div className="field field--short" key={addon.key}>
                  <label htmlFor={`${idPrefix}_addon_${addon.key}`}>
                    {addon.label} ({addon.basis === "per_item" ? "items" : "metres"})
                  </label>
                  <input
                    id={`${idPrefix}_addon_${addon.key}`}
                    inputMode="decimal"
                    value={draft.extras[addon.key] ?? ""}
                    onChange={(event) => onChange({ ...draft, extras: { ...draft.extras, [addon.key]: event.target.value } })}
                    maxLength={8}
                    autoComplete="off"
                    placeholder="none"
                  />
                </div>
              ),
            )}
        </div>
      )}

      {service && <EstimateLine estimate={estimate} originalVersionNo={originalVersionNo} />}
    </div>
  );
}

function EstimateLine({ estimate, originalVersionNo }: { estimate: Estimate; originalVersionNo?: number | null }) {
  if (estimate.kind === "none") return null;
  if (estimate.kind === "incomplete") return <p className="line-pricing__estimate muted">{estimate.message}</p>;
  if (estimate.kind === "loading") {
    return (
      <p className="line-pricing__estimate muted" role="status">
        Calculating…
      </p>
    );
  }
  if (estimate.kind === "problem") {
    return (
      <p className="line-pricing__estimate line-pricing__estimate--problem" role="status">
        {estimate.message}
      </p>
    );
  }
  const result = estimate.result;
  return (
    <div className="line-pricing__estimate" role="status">
      <p>
        Estimated price: <strong>{formatPesewas(result.subtotal_pesewas)}</strong>{" "}
        <span className="muted">
          (price list {result.version_no}
          {result.printed_sides !== null ? `; ${result.printed_sides} printed sides on ${result.sheets} sheets` : ""}
          {result.billable_area_m2 !== null ? `; charged as ${result.billable_area_m2} m² each` : ""})
        </span>
      </p>
      {originalVersionNo != null && originalVersionNo !== result.version_no && (
        <p className="muted">
          This line keeps its original price list ({originalVersionNo}), so the saved price may differ from this estimate.
        </p>
      )}
      {result.charges.length > 1 && (
        <ul className="line-pricing__charges muted">
          {result.charges.map((charge, index) => (
            <li key={index}>
              {charge.label}: {charge.unit_price_pesewas !== null && `${charge.quantity} ${charge.unit} × ${formatPesewas(charge.unit_price_pesewas)} = `}
              {formatPesewas(charge.amount_pesewas)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
