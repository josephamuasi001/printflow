import { invoke } from "@tauri-apps/api/core";
import { AlertTriangle, Printer, X } from "lucide-react";
import { createPortal } from "react-dom";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../../../api/client";
import {
  COLOUR_LABELS,
  confirmPrintOutcome,
  createPrintAttempt,
  describeSettings,
  downloadAttemptFile,
  getPrintSettings,
  linkDocumentLine,
  PAPER_MAX_LENGTH,
  reportPrintSubmission,
  SIDES_LABELS,
  type ColourChoice,
  type ConfirmedSettings,
  type PrintAttempt,
  type PrintPart,
  type PrintPartKey,
  type RequestedSettings,
  type SidesChoice,
} from "../../../api/documents";
import { getOrder, type OrderLine } from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { countPages } from "../../../utils/colourPages";
import { formatDateTime } from "../../../utils/format";

interface Props {
  documentId: string;
  name: string;
  orderId: string;
  orderNumber: string;
  /** documents.manage: may link the file to its order line here. */
  canLink: boolean;
  explain: (error: unknown) => ErrorView;
  onClose: () => void;
}

/** What the desktop app answers after printing (src-tauri/src/printing.rs). */
interface Printed {
  printer: string;
  job_id: number;
  pages_per_copy: number;
  copies: number;
  pages_sent: number;
}

type DialogResult =
  | { result: "cancelled" }
  | { result: "blocked"; printer: string; problems: string[] }
  | ({ result: "printed" } & Printed);

interface PrinterList {
  printers: string[];
  default: string | null;
}

/** Answers that mean the request changed: look at the settings again. */
const RECHECK_CODES = new Set(["settings_changed", "line_removed", "line_required", "pages_mismatch", "part_required", "reprint_reason_required"]);
/** T2: the job key of an ordinary file (a file with some pages in colour uses its part keys). */
const WHOLE_FILE = "file";
const REPRINT_REASON_MIN = 3;
const REPRINT_REASON_MAX = 500;

function pagesText(count: number): string {
  return `${count} ${count === 1 ? "page" : "pages"}`;
}

function desktopError(caught: unknown): ErrorView {
  return {
    message: typeof caught === "string" ? caught : "The desktop app could not print. Check the printer and try again.",
    items: [],
  };
}

/**
 * Printing one file (R3). The customer's settings come from the order line;
 * staff only choose the printer (and anything the line does not say).
 * "Print" sends the verified PDF, every page, straight to that printer with
 * those settings. PrintFlow checks first that the printer can do them and
 * never changes them silently: if it cannot, printing is refused with the
 * reason. The backup opens the Windows print dialog, pre-filled, and checks
 * what it returns the same way. Nothing prints without a staff click; staff
 * then confirm the result. Extras such as lamination are manual jobs.
 */
export function PrintDocumentDialog({ documentId, name, orderId, orderNumber, canLink, explain, onClose }: Props) {
  const [requested, setRequested] = useState<RequestedSettings | null>(null);
  const [printers, setPrinters] = useState<PrinterList | null>(null);
  const [printer, setPrinter] = useState("");
  const [paper, setPaper] = useState("");
  const [colour, setColour] = useState<ColourChoice | "">("");
  const [sides, setSides] = useState<SidesChoice | "">("");
  const [problems, setProblems] = useState<string[] | null>(null);
  const [attempt, setAttempt] = useState<PrintAttempt | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<"printing" | "dialog" | null>(null);
  const [failureReason, setFailureReason] = useState("");
  const [reporting, setReporting] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [blocked, setBlocked] = useState<{ printer: string; problems: string[] } | null>(null);
  /** K4: the job being printed now, and the jobs recorded as printed in this window. */
  const [partKey, setPartKey] = useState<PrintPartKey | null>(null);
  const [donePart, setDonePart] = useState<PrintPartKey[]>([]);
  /** T2: jobs sent to a printer in this window (the loaded settings know the earlier ones), and why it is printed again. */
  const [sentHere, setSentHere] = useState<string[]>([]);
  const [reprintReason, setReprintReason] = useState("");
  /** The verified print file of the current attempt, kept for a retry. */
  const fileRef = useRef<Uint8Array | null>(null);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    try {
      setRequested(await getPrintSettings(documentId));
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setLoading(false);
    }
  }, [documentId, explain]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    let active = true;
    invoke<PrinterList>("list_printers")
      .then((list) => {
        if (!active) return;
        setPrinters(list);
        setPrinter(list.default ?? list.printers[0] ?? "");
      })
      .catch((caught: unknown) => active && setError(desktopError(caught)));
    return () => {
      active = false;
    };
  }, []);

  const settings = requested?.state === "ready" ? requested.settings : null;
  const parts = settings ? (requested?.parts ?? []) : [];
  const part: PrintPart | null = parts.find((candidate) => candidate.key === partKey) ?? null;
  const values = {
    paper: settings?.paper ?? paper.trim(),
    // K4: each job of a mixed file has its own colour.
    colour: part ? part.colour : (settings?.colour ?? colour),
    sides: settings?.sides ?? sides,
    copies: settings?.copies ?? 1,
  };
  // T2: printing a job that was already sent is a free reprint, recorded with a reason.
  const jobKey = part ? part.key : WHOLE_FILE;
  const isReprint = settings !== null && ((requested?.already_sent ?? []).includes(jobKey) || sentHere.includes(jobKey));
  const reasonOk = !isReprint || reprintReason.trim().length >= REPRINT_REASON_MIN;
  const complete =
    Boolean(values.paper) &&
    values.paper.length <= PAPER_MAX_LENGTH &&
    Boolean(values.colour) &&
    Boolean(values.sides) &&
    (parts.length === 0 || part !== null);

  // Can the chosen printer print it as asked? Checked again on every change.
  useEffect(() => {
    if (!settings || !printer || !complete) {
      setProblems(null);
      return;
    }
    let active = true;
    setProblems(null);
    invoke<string[]>("check_printer", {
      printer,
      paper: values.paper,
      colour: values.colour,
      sides: values.sides,
      copies: values.copies,
      orientation: settings.orientation ?? null,
    })
      .then((found) => active && setProblems(found))
      .catch((caught: unknown) => active && setProblems([typeof caught === "string" ? caught : "The printer could not be checked."]));
    return () => {
      active = false;
    };
  }, [settings, printer, complete, values.paper, values.colour, values.sides, values.copies]);

  /** The attempt records what staff confirmed; the PDF is the verified file. */
  async function prepared(): Promise<{ attempt: PrintAttempt; file: Uint8Array } | null> {
    if (attempt?.outcome === "pending" && fileRef.current) return { attempt, file: fileRef.current };
    const confirmed: ConfirmedSettings = {
      paper: values.paper,
      colour: values.colour as ColourChoice,
      sides: values.sides as SidesChoice,
      copies: values.copies,
      chosen_by_staff: requested?.missing ?? [],
      part: part ? part.key : null,
    };
    try {
      const created = await createPrintAttempt(documentId, confirmed, isReprint ? reprintReason.trim() : null);
      setAttempt(created);
      const file = new Uint8Array(await (await downloadAttemptFile(created.id)).arrayBuffer());
      fileRef.current = file;
      return { attempt: created, file };
    } catch (caught) {
      setError(explain(caught));
      if (caught instanceof ApiError && RECHECK_CODES.has(caught.code)) await loadSettings();
      return null;
    }
  }

  function headers(current: PrintAttempt, target: string): Record<string, string> {
    const sent: Record<string, string> = {
      "x-printer": encodeURIComponent(target),
      "x-paper": encodeURIComponent(values.paper),
      "x-colour": values.colour,
      "x-sides": values.sides,
      "x-copies": String(values.copies),
      "x-job-name": `PrintFlow-${current.id}`,
    };
    // K4: only this job's pages, exactly as the backend recorded them on the attempt.
    const saved = current.settings;
    if (saved?.pages) sent["x-pages"] = saved.pages;
    if (saved?.grey_pages) sent["x-grey-pages"] = saved.grey_pages;
    // O3: the customer's Portrait or Landscape, as recorded on the attempt.
    if (saved?.orientation) sent["x-orientation"] = saved.orientation;
    return sent;
  }

  async function recordSent(current: PrintAttempt, printed: Printed) {
    fileRef.current = null;
    try {
      setAttempt(await reportPrintSubmission(current.id, printed.printer, false));
      const sentKey = current.settings?.part ?? WHOLE_FILE;
      setSentHere((sent) => (sent.includes(sentKey) ? sent : [...sent, sentKey]));
      setReprintReason("");
      const pages = `${printed.pages_per_copy} ${printed.pages_per_copy === 1 ? "page" : "pages"}`;
      const copies = `${printed.copies} ${printed.copies === 1 ? "copy" : "copies"}`;
      setMessage(`Sent ${pages} × ${copies} to ${printed.printer}. Check the pages, then confirm below.`);
    } catch (caught) {
      setError(explain(caught));
    }
  }

  async function print(withDialog: boolean) {
    if (busy) return;
    setBusy(withDialog ? "dialog" : "printing");
    setError(null);
    setMessage(null);
    setBlocked(null);
    try {
      const ready = await prepared();
      if (!ready) return;
      const options = { headers: headers(ready.attempt, printer) };
      if (!withDialog) {
        const printed = await invoke<Printed>("print_pdf", ready.file, options);
        await recordSent(ready.attempt, printed);
        return;
      }
      const answer = await invoke<DialogResult>("print_pdf_with_dialog", ready.file, options);
      if (answer.result === "printed") await recordSent(ready.attempt, answer);
      else if (answer.result === "blocked") setBlocked({ printer: answer.printer, problems: answer.problems });
      else setMessage("The Windows print dialog was closed. Nothing was printed.");
    } catch (caught) {
      setError(desktopError(caught));
    } finally {
      setBusy(null);
    }
  }

  async function finish(outcome: "printed" | "cancelled" | "failed") {
    if (!attempt) return;
    try {
      const updated = await confirmPrintOutcome(attempt.id, outcome, outcome === "failed" ? failureReason : undefined);
      setAttempt(updated);
      const extras = updated.settings?.extras ?? [];
      const printedPart = updated.settings?.part ?? null;
      const allDone =
        parts.length === 0 || (printedPart !== null && parts.every((p) => p.key === printedPart || donePart.includes(p.key)));
      if (outcome === "printed" && printedPart) setDonePart((done) => (done.includes(printedPart) ? done : [...done, printedPart]));
      setMessage(
        outcome === "printed" && extras.length > 0 && allDone
          ? `Recorded as printed. Now do the manual job for this file: ${extras.join(", ")}.`
          : `Recorded as ${outcome}.`,
      );
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }

  async function close() {
    if (attempt?.outcome === "pending") {
      try {
        setAttempt(await confirmPrintOutcome(attempt.id, "cancelled", "Staff closed the print window without printing."));
      } catch (caught) {
        setError(explain(caught));
        return;
      }
    }
    onClose();
  }

  const choosing = !attempt || attempt.outcome === "pending";
  /** Once a print is under way its settings are recorded: they stay as they are. */
  const locked = busy !== null || attempt !== null;
  const canPrint = choosing && complete && reasonOk && Boolean(printer) && problems !== null && problems.length === 0 && !busy;
  return createPortal(
    <div className="print-document-overlay" role="dialog" aria-modal="true" aria-labelledby="print-dialog-title">
      <div className="print-document-dialog">
        <header className="print-document-dialog__header">
          <div>
            <h2 id="print-dialog-title">Print document</h2>
            <p className="muted">{orderNumber} · {name}</p>
          </div>
          <button
            type="button"
            className="button button--secondary button--small button--icon"
            onClick={() => void close()}
            disabled={busy !== null}
          >
            <X aria-hidden="true" size={14} />
            Close
          </button>
        </header>
        <FormError error={error} />
        {message && <Notice>{message}</Notice>}

        {loading && <p className="muted">Reading the order line…</p>}
        {!loading && requested?.state === "pages_mismatch" && (
          <p className="print-settings__extra" role="alert">
            <AlertTriangle aria-hidden="true" size={16} /> This file does not have the{" "}
            {requested.settings?.page_count ?? "same number of"} pages its order line was priced for, so its colour pages
            ({requested.settings?.colour_pages}) cannot be printed safely. Correct the order line&apos;s pages and colour pages first.
          </p>
        )}
        {!loading && requested && requested.state !== "ready" && requested.state !== "pages_mismatch" && (
          <LinkLineStep
            key={`${requested.state}-${requested.line?.id ?? "none"}`}
            documentId={documentId}
            orderId={orderId}
            requested={requested}
            canLink={canLink}
            explain={explain}
            onLinked={async () => {
              setError(null);
              setMessage("The file is linked to its order line.");
              await loadSettings();
            }}
          />
        )}

        {!loading && settings && choosing && (
          <section className="print-plan" aria-label="What will print">
            <dl className="step-facts">
              <dt>Prints</dt>
              <dd>
                <strong>
                  {describeSettings({
                    ...values,
                    paper: values.paper || null,
                    colour: values.colour || null,
                    sides: values.sides || null,
                    colour_pages: part ? null : settings.colour_pages,
                    part: part?.key ?? null,
                    pages: part?.pages ?? null,
                    orientation: settings.orientation ?? null,
                  })}
                </strong>
                <span className="muted">
                  {requested?.source === "order_line" && requested.line
                    ? ` (order line ${requested.line.line_no}: ${requested.line.description})`
                    : " (the customer's request)"}
                </span>
              </dd>
              {settings.extras.length > 0 && (
                <>
                  <dt>After printing</dt>
                  <dd>{settings.extras.join(", ")} (by hand)</dd>
                </>
              )}
            </dl>

            {parts.length > 0 && (
              <fieldset className="print-parts" disabled={locked}>
                <legend>
                  Some pages in colour ({settings.colour_pages}). Print each part separately, on the right printer:
                </legend>
                {parts.map((candidate) => (
                  <label key={candidate.key} className={`print-parts__option${partKey === candidate.key ? " print-parts__option--chosen" : ""}`}>
                    <input
                      type="radio"
                      name="print-part"
                      value={candidate.key}
                      checked={partKey === candidate.key}
                      onChange={() => setPartKey(candidate.key)}
                    />
                    <span>
                      <strong>
                        {candidate.label}
                        {donePart.includes(candidate.key) ? " (printed)" : ""}
                      </strong>
                      <span className="muted">
                        {" "}
                        Pages {candidate.pages_label} ({pagesText(candidate.page_total)} per copy), {COLOUR_LABELS[candidate.colour].toLowerCase()}
                      </span>
                      {candidate.grey_pages_label && (
                        <span className="print-parts__note">
                          {countPages(candidate.grey_pages_label) === 1
                            ? `Double-sided: page ${candidate.grey_pages_label} shares a sheet with a colour page, so it comes out here in greys.`
                            : `Double-sided: pages ${candidate.grey_pages_label} share sheets with colour pages, so they come out here in greys.`}{" "}
                          Put these sheets back in their place in the black and white stack.
                        </span>
                      )}
                    </span>
                  </label>
                ))}
              </fieldset>
            )}

            {(settings.paper === null || settings.colour === null || settings.sides === null) && (
              <div className="print-plan__choose">
                <p className="muted">The order does not say everything. Choose:</p>
                {settings.paper === null && (
                  <div className="field">
                    <label htmlFor="print-paper">Paper</label>
                    <input id="print-paper" value={paper} maxLength={PAPER_MAX_LENGTH} placeholder="A4" disabled={locked} onChange={(event) => setPaper(event.target.value)} />
                  </div>
                )}
                {settings.colour === null && (
                  <div className="field">
                    <label htmlFor="print-colour">Colour</label>
                    <select id="print-colour" value={colour} disabled={locked} onChange={(event) => setColour(event.target.value as ColourChoice | "")}>
                      <option value="">Choose…</option>
                      <option value="black_white">{COLOUR_LABELS.black_white}</option>
                      <option value="colour">{COLOUR_LABELS.colour}</option>
                    </select>
                  </div>
                )}
                {settings.sides === null && (
                  <div className="field">
                    <label htmlFor="print-sides">Sides</label>
                    <select id="print-sides" value={sides} disabled={locked} onChange={(event) => setSides(event.target.value as SidesChoice | "")}>
                      <option value="">Choose…</option>
                      <option value="single">{SIDES_LABELS.single}</option>
                      <option value="double">{SIDES_LABELS.double}</option>
                    </select>
                  </div>
                )}
              </div>
            )}

            {isReprint && (
              <div className="print-settings__extra print-reprint" role="note">
                <AlertTriangle aria-hidden="true" size={16} />
                <div className="field">
                  <label htmlFor="print-reprint-reason">
                    {part ? "These pages were" : "This file was"} already printed. Printing again is recorded as a free reprint, with your name. Why
                    is it printed again?
                  </label>
                  <input
                    id="print-reprint-reason"
                    value={reprintReason}
                    maxLength={REPRINT_REASON_MAX}
                    placeholder="e.g. paper jam on page 3"
                    disabled={locked}
                    onChange={(event) => setReprintReason(event.target.value)}
                  />
                </div>
              </div>
            )}

            <div className="field print-plan__printer">
              <label htmlFor="print-printer">Printer</label>
              <select
                id="print-printer"
                value={printer}
                disabled={busy !== null || printers === null}
                onChange={(event) => setPrinter(event.target.value)}
              >
                {printers === null && <option value="">Finding printers…</option>}
                {printers?.printers.length === 0 && <option value="">No printers installed</option>}
                {printers?.printers.map((item) => (
                  <option key={item} value={item}>
                    {item}
                    {item === printers.default ? " (default)" : ""}
                  </option>
                ))}
              </select>
            </div>
            {complete && printer && problems === null && <p className="muted">Checking the printer…</p>}
            {problems && problems.length > 0 && (
              <div className="print-settings__extra print-plan__problems" role="alert">
                <AlertTriangle aria-hidden="true" size={16} />
                <div>
                  <strong>{printer} cannot print it as the customer asked:</strong>
                  <ul>
                    {problems.map((problem) => (
                      <li key={problem}>{problem}</li>
                    ))}
                  </ul>
                  Choose another printer.
                </div>
              </div>
            )}
            {blocked && (
              <div className="print-settings__extra print-plan__problems" role="alert">
                <AlertTriangle aria-hidden="true" size={16} />
                <div>
                  <strong>Not printed. The Windows dialog changed the customer's settings on {blocked.printer}:</strong>
                  <ul>
                    {blocked.problems.map((problem) => (
                      <li key={problem}>{problem}</li>
                    ))}
                  </ul>
                  Press Print above to print with the customer's settings, or choose another printer.
                </div>
              </div>
            )}

            <div className="button-row">
              <button type="button" className="button button--icon" disabled={!canPrint} onClick={() => void print(false)}>
                <Printer aria-hidden="true" size={16} />
                {busy === "printing" ? "Printing…" : "Print"}
              </button>
              <button
                type="button"
                className="button button--secondary"
                disabled={!complete || !reasonOk || !printer || busy !== null}
                onClick={() => void print(true)}
              >
                {busy === "dialog" ? "Windows print dialog open…" : "Use the Windows print dialog"}
              </button>
            </div>
          </section>
        )}

        {attempt?.outcome === "submitted" && (
          <section className="print-job-decision" aria-label="Confirm print result">
            <p>
              Sent {attempt.submitted_at ? `at ${formatDateTime(attempt.submitted_at)}` : ""} to {attempt.printer_name ?? "the printer"}. Did
              every page come out right?
            </p>
            <div className="button-row">
              <button type="button" className="button" onClick={() => void finish("printed")}>Confirm printed</button>
              <button type="button" className="button button--secondary" onClick={() => void finish("cancelled")}>Cancelled</button>
              {!reporting && (
                <button type="button" className="button button--secondary" onClick={() => setReporting(true)}>It did not print</button>
              )}
            </div>
            {reporting && (
              <div className="form-grid form-grid--top">
                <label className="field">
                  <span>What went wrong?</span>
                  <input value={failureReason} maxLength={500} autoFocus onChange={(event) => setFailureReason(event.target.value)} />
                </label>
                <div className="button-row">
                  <button type="button" className="button button--danger" disabled={!failureReason.trim()} onClick={() => void finish("failed")}>
                    Record failure
                  </button>
                </div>
              </div>
            )}
          </section>
        )}
        {attempt && ["printed", "cancelled", "failed"].includes(attempt.outcome) && (
          <p className="muted">Outcome recorded: {attempt.outcome}. {attempt.reason}</p>
        )}
        {attempt && ["printed", "cancelled", "failed"].includes(attempt.outcome) && parts.length > 0 && (
          <div className="button-row">
            {parts
              .filter((candidate) => !donePart.includes(candidate.key))
              .map((candidate) => (
                <button
                  key={candidate.key}
                  type="button"
                  className="button button--icon"
                  onClick={() => {
                    // A new attempt for the next part (or a retry); nothing prints until Print is pressed.
                    setAttempt(null);
                    fileRef.current = null;
                    setPartKey(candidate.key);
                    setMessage(null);
                    setError(null);
                    setBlocked(null);
                    setReporting(false);
                    setFailureReason("");
                  }}
                >
                  <Printer aria-hidden="true" size={16} />
                  Print the {candidate.label.toLowerCase()} next
                </button>
              ))}
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}

// --- a file without a usable line ------------------------------------------------------------------------

interface LinkProps {
  documentId: string;
  orderId: string;
  requested: RequestedSettings;
  canLink: boolean;
  explain: (error: unknown) => ErrorView;
  onLinked: () => Promise<void>;
}

function LinkLineStep({ documentId, orderId, requested, canLink, explain, onLinked }: LinkProps) {
  const [lines, setLines] = useState<OrderLine[] | null>(null);
  const [lineId, setLineId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    if (!canLink) return;
    let active = true;
    getOrder(orderId)
      .then((order) => {
        if (!active) return;
        const usable = order.lines.filter((line) => line.removed_at === null);
        setLines(usable);
        if (usable.length === 1) setLineId(usable[0].id);
      })
      .catch((caught: unknown) => active && setError(explain(caught)));
    return () => {
      active = false;
    };
  }, [canLink, orderId, explain]);

  async function link() {
    setBusy(true);
    setError(null);
    try {
      await linkDocumentLine(documentId, lineId);
      await onLinked();
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  const problem =
    requested.state === "line_removed"
      ? `This file's order line (line ${requested.line?.line_no ?? "?"}) was removed. Choose the line it is printed for before printing.`
      : "This file is not linked to an order line yet, so PrintFlow does not know how to print it. Choose its line first.";
  return (
    <section className="print-plan" aria-label="Choose the order line">
      <p className="print-settings__extra">
        <AlertTriangle aria-hidden="true" size={16} /> {problem}
      </p>
      {!canLink && <p className="muted">Ask someone who manages documents to choose the line on the order page.</p>}
      {canLink && lines !== null && lines.length === 0 && <p className="muted">The order has no active lines.</p>}
      {canLink && lines !== null && lines.length > 0 && (
        <div className="form-grid form-grid--top">
          <div className="field">
            <label htmlFor="print-link-line">Order line</label>
            <select id="print-link-line" value={lineId} disabled={busy} onChange={(event) => setLineId(event.target.value)}>
              <option value="">Choose…</option>
              {lines.map((line) => (
                <option key={line.id} value={line.id}>
                  {line.line_no}. {line.description} ({line.copies} {line.copies === 1 ? "copy" : "copies"})
                </option>
              ))}
            </select>
          </div>
          <div className="button-row">
            <button type="button" className="button" disabled={busy || !lineId} onClick={() => void link()}>
              {busy ? "Linking…" : "Link to this line"}
            </button>
          </div>
        </div>
      )}
      <FormError error={error} />
    </section>
  );
}
