import { FileText, Plus, Trash2, Upload } from "lucide-react";

import { ACCEPTED_EXTENSIONS } from "../../../api/documents";
import { COLOUR_MODE_OPTIONS, LIMITS, type ColourMode, type LineInput, type LinePricingInput } from "../../../api/orders";
import { COLOUR, type ServiceRecord } from "../../../api/pricing";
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
  /** T3: the customer's file (pen drive or this PC): attached when the order is saved, its pages counted by the backend. */
  file?: File;
}

let nextKey = 1;

export function emptyLine(): DraftLine {
  return { key: nextKey++, description: "", copies: "1", colour_mode: "black_white", notes: "", pricing: emptyPricing(), estimate: null };
}

/** T3: a line for one file; its name is the description (without the extension). */
export function fileLine(file: File): DraftLine {
  const dot = file.name.lastIndexOf(".");
  const name = (dot > 0 ? file.name.slice(0, dot) : file.name).trim() || file.name;
  return { ...emptyLine(), description: name.slice(0, LIMITS.descriptionMax), file };
}

/**
 * T3: a file line is saved unpriced (with the colour chosen), its file is
 * attached, then the backend prices it with the pages it counted. Returns
 * the line, and the price choices to send once the file is attached (null:
 * not priced here).
 */
export function toFileLineInput(
  draft: DraftLine,
  label: string,
  services: ServiceRecord[] = [],
): { line: LineInput; pricing: LinePricingInput | null } | string {
  const copies = draft.copies.trim();
  if (!/^\d+$/.test(copies) || Number(copies) < 1 || Number(copies) > LIMITS.maxCopies) {
    return `${label}: copies must be a whole number from 1 to ${LIMITS.maxCopies.toLocaleString()}.`;
  }
  const base = { description: draft.description, copies: Number(copies), notes: draft.notes.trim() ? draft.notes : null };
  if (!draft.pricing.serviceId) return { line: { ...base, colour_mode: draft.colour_mode }, pricing: null };
  const service = services.find((candidate) => candidate.id === draft.pricing.serviceId);
  if (!service) return `${label}: the chosen service is no longer available. Choose another one.`;
  const pricing = toPricingInput(draft.pricing, service, label, true);
  if (typeof pricing === "string") return pricing;
  const colour: ColourMode = draft.pricing.selections[COLOUR] === "colour" || draft.pricing.colourPages !== null ? "colour" : "black_white";
  return { line: { ...base, colour_mode: colour }, pricing };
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
  /** T3: price with the pages counted from the line's files (default: the line carries a file). */
  pagesFromFile?: boolean;
}

/** Description, copies, notes, and either a service with its choices or (unpriced) the colour. */
export function LineFields({ idPrefix, line, onChange, autoFocus, pricing, allowUnpriced = true, originalVersionNo, onEstimate, pagesFromFile = line.file !== undefined }: FieldsProps) {
  const priced = pricing !== undefined && line.pricing.serviceId !== "";
  return (
    <>
    {line.file && (
      <p className="line-file">
        <FileText aria-hidden="true" size={16} />
        <span>
          {line.file.name} <span className="muted">· attached when the order is saved; its pages are counted from the file</span>
        </span>
      </p>
    )}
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
        pagesFromFile={pagesFromFile}
      />
    )}
    </>
  );
}

interface EditorProps {
  lines: DraftLine[];
  onChange: (update: (lines: DraftLine[]) => DraftLine[]) => void;
  pricing?: PricingContext;
  /** T3: this employee may attach files (pen drive, this PC): one line per file. */
  canAddFiles?: boolean;
}

/** The list of lines on a new order: at least one, at most 100. */
export function OrderLinesEditor({ lines, onChange, pricing, canAddFiles = false }: EditorProps) {
  function addFiles(files: FileList) {
    const added = Array.from(files).map(fileLine);
    // An untouched first line is replaced by the files.
    onChange((current) => {
      const blank = current.length === 1 && !current[0].file && current[0].description.trim() === "" && current[0].pricing.serviceId === "";
      return [...(blank ? [] : current), ...added].slice(0, LIMITS.maxLines);
    });
  }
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
      {canAddFiles && (
        <>
          <input
            id="new_order_files"
            className="visually-hidden"
            type="file"
            multiple
            accept={ACCEPTED_EXTENSIONS}
            disabled={lines.length >= LIMITS.maxLines}
            onChange={(event) => {
              if (event.target.files?.length) addFiles(event.target.files);
              event.target.value = "";
            }}
          />
          <label htmlFor="new_order_files" className="button button--secondary button--icon lines-editor__files">
            <Upload aria-hidden="true" size={16} />
            Files from this PC or pen drive
          </label>
          <p className="field__hint">
            One line per file. The pages are counted from each file, so they are never typed. Word, Excel and PowerPoint
            files are counted once they are converted.
          </p>
        </>
      )}
    </fieldset>
  );
}
