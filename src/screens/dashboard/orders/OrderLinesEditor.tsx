import { Plus, Trash2 } from "lucide-react";

import { COLOUR_MODE_OPTIONS, LIMITS, type ColourMode, type LineInput } from "../../../api/orders";

/** One document or piece of work as typed in a form (copies kept as text while typing). */
export interface DraftLine {
  key: number;
  description: string;
  copies: string;
  colour_mode: ColourMode;
  notes: string;
}

let nextKey = 1;

export function emptyLine(): DraftLine {
  return { key: nextKey++, description: "", copies: "1", colour_mode: "black_white", notes: "" };
}

/**
 * Turn a draft into what the backend expects. Only the copies are checked
 * here (so a typo like "2x" gets a clear message); the backend checks every
 * rule again and explains anything else.
 */
export function toLineInput(draft: DraftLine, label: string): LineInput | string {
  const copies = draft.copies.trim();
  if (!/^\d+$/.test(copies) || Number(copies) < 1 || Number(copies) > LIMITS.maxCopies) {
    return `${label}: copies must be a whole number from 1 to ${LIMITS.maxCopies.toLocaleString()}.`;
  }
  return {
    description: draft.description,
    copies: Number(copies),
    colour_mode: draft.colour_mode,
    notes: draft.notes.trim() ? draft.notes : null,
  };
}

interface FieldsProps {
  idPrefix: string;
  line: DraftLine;
  onChange: (line: DraftLine) => void;
  autoFocus?: boolean;
}

/** Description, copies, colour and notes for one line. */
export function LineFields({ idPrefix, line, onChange, autoFocus }: FieldsProps) {
  return (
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
  );
}

interface EditorProps {
  lines: DraftLine[];
  onChange: (lines: DraftLine[]) => void;
}

/** The list of lines on a new order: at least one, at most 100. */
export function OrderLinesEditor({ lines, onChange }: EditorProps) {
  function update(index: number, line: DraftLine) {
    onChange(lines.map((item, i) => (i === index ? line : item)));
  }
  return (
    <fieldset className="lines-editor">
      <legend>Documents and work</legend>
      <p className="field__hint">One line per document. Prices are added in a later version of PrintFlow.</p>
      <ol className="lines-editor__list">
        {lines.map((line, index) => (
          <li key={line.key} className="lines-editor__item">
            <div className="lines-editor__heading">
              <strong>Line {index + 1}</strong>
              {lines.length > 1 && (
                <button
                  type="button"
                  className="button button--secondary button--small button--icon"
                  onClick={() => onChange(lines.filter((_, i) => i !== index))}
                  aria-label={`Remove line ${index + 1}`}
                >
                  <Trash2 aria-hidden="true" size={14} />
                  Remove
                </button>
              )}
            </div>
            <LineFields idPrefix={`line_${index + 1}`} line={line} onChange={(next) => update(index, next)} autoFocus={index > 0 && index === lines.length - 1 && line.description === ""} />
          </li>
        ))}
      </ol>
      <button
        type="button"
        className="button button--secondary button--icon"
        disabled={lines.length >= LIMITS.maxLines}
        onClick={() => onChange([...lines, emptyLine()])}
      >
        <Plus aria-hidden="true" size={16} />
        Add another line
      </button>
    </fieldset>
  );
}
