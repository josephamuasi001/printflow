import { Plus, Trash2 } from "lucide-react";

import { COLOUR_MODE_OPTIONS, LIMITS, type ColourMode, type LineInput } from "../../../api/orders";
import type { ServiceRecord } from "../../../api/pricing";
import type { ErrorView } from "../../../components/Form";
import { emptyPricing, LinePricingFields, toPricingInput, type PricingDraft } from "./LinePricingFields";

/** One document or piece of work as typed in a form (copies kept as text while typing). */
export interface DraftLine {
  key: number;
  description: string;
  copies: string;
  colour_mode: ColourMode;
  notes: string;
  /** Phase 6: the service and choices it is priced with (serviceId "" = not priced). */
  pricing: PricingDraft;
  /** The backend's latest estimate for this line, to notice a price change on save. */
  estimate: number | null;
}

let nextKey = 1;

export function emptyLine(): DraftLine {
  return { key: nextKey++, description: "", copies: "1", colour_mode: "black_white", notes: "", pricing: emptyPricing(), estimate: null };
}

/** The services a line may be priced with, and how to explain errors (absent: no prices shown). */
export interface PricingContext {
  services: ServiceRecord[];
  explain: (error: unknown) => ErrorView;
}

/**
 * Turn a draft into what the backend expects. Only the copies and the shape
 * of the price choices are checked here (so a typo like "2x" gets a clear
 * message); the backend checks every rule again and explains anything else.
 */
export function toLineInput(draft: DraftLine, label: string, services: ServiceRecord[] = []): LineInput | string {
  const copies = draft.copies.trim();
  if (!/^\d+$/.test(copies) || Number(copies) < 1 || Number(copies) > LIMITS.maxCopies) {
    return `${label}: copies must be a whole number from 1 to ${LIMITS.maxCopies.toLocaleString()}.`;
  }
  const base = { description: draft.description, copies: Number(copies), notes: draft.notes.trim() ? draft.notes : null };
  if (!draft.pricing.serviceId) return { ...base, colour_mode: draft.colour_mode };
  const service = services.find((candidate) => candidate.id === draft.pricing.serviceId);
  if (!service) return `${label}: the chosen service is no longer available. Choose another one.`;
  const pricing = toPricingInput(draft.pricing, service, label);
  if (typeof pricing === "string") return pricing;
  // Priced lines take their colour from the price choices.
  return { ...base, pricing };
}

interface FieldsProps {
  idPrefix: string;
  line: DraftLine;
  onChange: (line: DraftLine) => void;
  autoFocus?: boolean;
  /** Present when this employee may price lines (pricing.view). */
  pricing?: PricingContext;
  /** false for a line that is already priced. */
  allowUnpriced?: boolean;
  originalVersionNo?: number | null;
  /** The backend's estimate arrived (applied as an update of the latest line, not this render's copy). */
  onEstimate?: (estimate: number | null) => void;
}

/** Description, copies, notes, and either a service with its choices or (unpriced) the colour. */
export function LineFields({ idPrefix, line, onChange, autoFocus, pricing, allowUnpriced = true, originalVersionNo, onEstimate }: FieldsProps) {
  const priced = pricing !== undefined && line.pricing.serviceId !== "";
  return (
    <>
    <div className="line-fields">
      <div className="field line-fields__description">
        <label htmlFor={`${idPrefix}_description`}>Document or work</label>
        <input
          id={`${idPrefix}_description`}
          value={line.description}
          onChange={(event) => onChange({ ...line, description: event.target.value })}
          maxLength={LIMITS.descriptionMax}
          autoComplete="off"
          autoFocus={autoFocus}
          placeholder="e.g. Admission letter"
        />
      </div>
      <div className="field line-fields__copies">
        <label htmlFor={`${idPrefix}_copies`}>Copies</label>
        <input
          id={`${idPrefix}_copies`}
          inputMode="numeric"
          value={line.copies}
          onChange={(event) => onChange({ ...line, copies: event.target.value })}
          maxLength={6}
          autoComplete="off"
        />
      </div>
      {!priced && (
      <div className="field line-fields__colour">
        <label htmlFor={`${idPrefix}_colour`}>Colour</label>
        <select
          id={`${idPrefix}_colour`}
          value={line.colour_mode}
          onChange={(event) => onChange({ ...line, colour_mode: event.target.value as ColourMode })}
        >
          {COLOUR_MODE_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
      )}
      <div className="field line-fields__notes">
        <label htmlFor={`${idPrefix}_notes`}>
          Notes <span className="muted">(optional)</span>
        </label>
        <input
          id={`${idPrefix}_notes`}
          value={line.notes}
          onChange={(event) => onChange({ ...line, notes: event.target.value })}
          maxLength={LIMITS.lineNotesMax}
          autoComplete="off"
          placeholder="e.g. pages 1-3 only, staple"
        />
      </div>
    </div>
    {pricing && (
      <LinePricingFields
        idPrefix={idPrefix}
        services={pricing.services}
        draft={line.pricing}
        onChange={(next) => onChange({ ...line, pricing: next })}
        copies={line.copies}
        allowUnpriced={allowUnpriced}
        originalVersionNo={originalVersionNo}
        explain={pricing.explain}
        onEstimate={onEstimate}
      />
    )}
    </>
  );
}

interface EditorProps {
  lines: DraftLine[];
  onChange: (update: (lines: DraftLine[]) => DraftLine[]) => void;
  pricing?: PricingContext;
}

/** The list of lines on a new order: at least one, at most 100. */
export function OrderLinesEditor({ lines, onChange, pricing }: EditorProps) {
  // Functional updates: a late estimate must not overwrite what was typed meanwhile.
  function update(key: number, change: (line: DraftLine) => DraftLine) {
    onChange((current) => current.map((item) => (item.key === key ? change(item) : item)));
  }
  return (
    <fieldset className="lines-editor">
      <legend>Documents and work</legend>
      <p className="field__hint">
        One line per document.
        {pricing
          ? " Choose the service to price a line; the price shown is the backend's estimate and is calculated again when the order is saved."
          : ""}
      </p>
      <ol className="lines-editor__list">
        {lines.map((line, index) => (
          <li key={line.key} className="lines-editor__item">
            <div className="lines-editor__heading">
              <strong>Line {index + 1}</strong>
              {lines.length > 1 && (
                <button
                  type="button"
                  className="button button--secondary button--small button--icon"
                  onClick={() => onChange((current) => current.filter((item) => item.key !== line.key))}
                  aria-label={`Remove line ${index + 1}`}
                >
                  <Trash2 aria-hidden="true" size={14} />
                  Remove
                </button>
              )}
            </div>
            <LineFields
              idPrefix={`line_${index + 1}`}
              line={line}
              onChange={(next) => update(line.key, () => next)}
              autoFocus={index > 0 && index === lines.length - 1 && line.description === ""}
              pricing={pricing}
              onEstimate={(estimate) => update(line.key, (current) => ({ ...current, estimate }))}
            />
          </li>
        ))}
      </ol>
      <button
        type="button"
        className="button button--secondary button--icon"
        disabled={lines.length >= LIMITS.maxLines}
        onClick={() => onChange((current) => [...current, emptyLine()])}
      >
        <Plus aria-hidden="true" size={16} />
        Add another line
      </button>
    </fieldset>
  );
}
