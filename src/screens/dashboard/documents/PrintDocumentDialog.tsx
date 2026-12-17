import { invoke } from "@tauri-apps/api/core";
import { AlertTriangle, CheckSquare, Printer, X } from "lucide-react";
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
  type RequestedSettings,
  type SettingName,
  type SidesChoice,
} from "../../../api/documents";
import { getOrder, type OrderLine } from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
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

interface SpoolerSubmission {
  printer_name: string;
  job_id: number;
}

/** Answers that mean the request changed: look at the settings again. */
const RECHECK_CODES = new Set(["settings_changed", "line_removed", "line_required"]);

/**
 * Printing one file (Phase 8, Phase 12 M5):
 * 1. staff tick every printer setting the file's order line asks for
 *    (and choose what the line does not say);
 * 2. "Prepare print" creates the attempt WITH that confirmation and fetches
 *    the verified PDF;
 * 3. staff open the Windows print dialog themselves and record the result.
 * Extras such as lamination are manual jobs, shown separately. Nothing is
 * printed automatically; every reprint asks for a new confirmation.
 */
export function PrintDocumentDialog({ documentId, name, orderId, orderNumber, canLink, explain, onClose }: Props) {
  const [requested, setRequested] = useState<RequestedSettings | null>(null);
  const [attempt, setAttempt] = useState<PrintAttempt | null>(null);
  const [fileUrl, setFileUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [preparing, setPreparing] = useState(false);
  const [printing, setPrinting] = useState(false);
  const [dialogClosed, setDialogClosed] = useState(false);
  const [failureReason, setFailureReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const urlRef = useRef<string | null>(null);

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
    document.body.classList.add("printing-document");
    return () => {
      document.body.classList.remove("printing-document");
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    };
  }, []);

  async function prepare(confirmed: ConfirmedSettings) {
    setPreparing(true);
    setError(null);
    setMessage(null);
    try {
      const created = await createPrintAttempt(documentId, confirmed);
      setAttempt(created);
      const file = await downloadAttemptFile(created.id);
      const url = URL.createObjectURL(file);
      urlRef.current = url;
      setFileUrl(url);
    } catch (caught) {
      setError(explain(caught));
      if (caught instanceof ApiError && RECHECK_CODES.has(caught.code)) await loadSettings();
    } finally {
      setPreparing(false);
    }
  }

  async function print() {
    if (!attempt || !fileUrl || printing) return;
    setError(null);
    setMessage(null);
    setPrinting(true);
    const oldTitle = document.title;
    const afterPrint = async () => {
      window.removeEventListener("afterprint", afterPrint);
      document.title = oldTitle;
      try {
        const submission = await invoke<SpoolerSubmission | null>("finish_print_monitor", {
          attemptId: attempt.id,
        });
        if (submission) {
          const updated = await reportPrintSubmission(attempt.id, submission.printer_name, false);
          setAttempt(updated);
          setMessage(`Windows accepted the job on ${submission.printer_name}. Confirm the result after checking the print.`);
        } else {
          setMessage("PrintFlow could not match a job in the Windows queue. Check the Windows printer queue before recording the result.");
        }
      } catch (caught) {
        setError(explain(caught));
      } finally {
        setDialogClosed(true);
        setPrinting(false);
      }
    };
    document.title = `PrintFlow-${attempt.id}`;
    window.addEventListener("afterprint", afterPrint, { once: true });
    try {
      await invoke("start_print_monitor", { attemptId: attempt.id });
      window.print();
    } catch (caught) {
      window.removeEventListener("afterprint", afterPrint);
      document.title = oldTitle;
      setError(explain(caught));
      setDialogClosed(true);
      setPrinting(false);
    }
  }

  async function submitManually() {
    if (!attempt) return;
    try {
      const updated = await reportPrintSubmission(attempt.id, null, true);
      setAttempt(updated);
      setMessage("Recorded as submitted based on your check of the Windows printer queue.");
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }

  async function finish(outcome: "printed" | "cancelled" | "failed") {
    if (!attempt) return;
    try {
      const updated = await confirmPrintOutcome(
        attempt.id,
        outcome,
        outcome === "failed" ? failureReason : undefined,
      );
      setAttempt(updated);
      const extras = updated.settings?.extras ?? [];
      setMessage(
        outcome === "printed" && extras.length > 0
          ? `Recorded as printed. Now do the manual job for this file: ${extras.join(", ")}.`
          : `Recorded as ${outcome}.`,
      );
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }

  async function close() {
    if (attempt?.outcome === "pending" && !printing) {
      try {
        const updated = await confirmPrintOutcome(attempt.id, "cancelled", "Staff closed the print dialog.");
        setAttempt(updated);
      } catch (caught) {
        setError(explain(caught));
        return;
      }
    }
    onClose();
  }

  const awaitingDecision = dialogClosed && attempt?.outcome === "pending";
  const saved = attempt?.settings ?? null;
  return createPortal(
    <div className="print-document-overlay" role="dialog" aria-modal="true" aria-labelledby="print-dialog-title">
      <div className="print-document-dialog">
        <header className="print-document-dialog__header no-print">
          <div>
            <h2 id="print-dialog-title">Print document</h2>
            <p className="muted">{orderNumber} · {name}</p>
          </div>
          <button
            type="button"
            className="button button--secondary button--small button--icon"
            onClick={() => void close()}
            disabled={printing || preparing}
          >
            <X aria-hidden="true" size={14} />
            Close
          </button>
        </header>
        <FormError error={error} />
        {message && <Notice>{message}</Notice>}

        {!attempt && loading && <p className="muted no-print">Reading the order line…</p>}
        {!attempt && !loading && requested && requested.state !== "ready" && (
          <LinkLineStep
            key={`${requested.state}-${requested.line?.id ?? "none"}`}
            documentId={documentId}
            orderId={orderId}
            requested={requested}
            canLink={canLink}
            explain={explain}
            onLinked={async () => {
              setError(null);
              setMessage("The file is linked to its order line. Check the settings below.");
              await loadSettings();
            }}
          />
        )}
        {!attempt && !loading && requested?.state === "ready" && requested.settings && (
          <SettingsChecklist
            key={JSON.stringify(requested)}
            requested={requested}
            busy={preparing}
            onConfirm={(confirmed) => void prepare(confirmed)}
          />
        )}

        {saved && (
          <section className="print-settings no-print" aria-label="Confirmed printer settings">
            <p>
              <CheckSquare aria-hidden="true" size={16} /> Printer settings confirmed
              {attempt?.settings_confirmed_at ? ` at ${formatDateTime(attempt.settings_confirmed_at)}` : ""}:{" "}
              <strong>{describeSettings(saved)}</strong>
            </p>
            <p className="muted">Choose exactly these in the Windows print dialog.</p>
            {saved.extras.length > 0 && (
              <p className="print-settings__extra">
                <AlertTriangle aria-hidden="true" size={16} /> After printing (manual, not a printer setting):{" "}
                <strong>{saved.extras.join(", ")}</strong>
              </p>
            )}
          </section>
        )}
        {attempt && !fileUrl && preparing && <p className="muted no-print">Verifying the prepared PDF…</p>}
        {fileUrl && (
          <>
            <iframe className="print-document-dialog__pdf" title={`Prepared PDF: ${name}`} src={fileUrl} />
            {attempt && !dialogClosed && attempt.outcome === "pending" && (
              <div className="button-row no-print">
                <button type="button" className="button button--icon" onClick={() => void print()} disabled={printing}>
                  <Printer aria-hidden="true" size={16} />
                  {printing ? "Windows print dialog open…" : "Open Windows print dialog"}
                </button>
              </div>
            )}
          </>
        )}
        {awaitingDecision && attempt && (
          <section className="print-job-decision no-print" aria-label="Print result">
            <p><AlertTriangle aria-hidden="true" size={16} /> PrintFlow did not observe a matching Windows spooler job.</p>
            <p className="muted">Check the selected printer's Windows queue. Do not mark this Printed unless the pages came out successfully.</p>
            <div className="button-row">
              <button type="button" className="button" onClick={() => void submitManually()}>
                Windows accepted the job
              </button>
              <button type="button" className="button button--secondary" onClick={() => void finish("cancelled")}>
                Cancelled
              </button>
            </div>
            <label className="field">
              <span>Failure reason (required)</span>
              <input value={failureReason} maxLength={500} onChange={(event) => setFailureReason(event.target.value)} />
            </label>
            <button type="button" className="button button--danger" onClick={() => void finish("failed")}>
              Record failure
            </button>
          </section>
        )}
        {attempt?.outcome === "submitted" && (
          <section className="print-job-decision no-print" aria-label="Confirm print result">
            <p>Submitted {attempt.submitted_at ? `at ${formatDateTime(attempt.submitted_at)}` : ""} to {attempt.printer_name ?? "the selected printer"}.</p>
            <p className="muted">Windows accepted the job; this does not confirm that the pages printed.</p>
            <div className="button-row">
              <button type="button" className="button" onClick={() => void finish("printed")}>Confirm printed</button>
              <button type="button" className="button button--secondary" onClick={() => void finish("cancelled")}>Cancelled</button>
            </div>
            <label className="field">
              <span>Failure reason (required)</span>
              <input value={failureReason} maxLength={500} onChange={(event) => setFailureReason(event.target.value)} />
            </label>
            <button type="button" className="button button--danger" onClick={() => void finish("failed")}>Record failure</button>
          </section>
        )}
        {attempt && ["printed", "cancelled", "failed"].includes(attempt.outcome) && (
          <p className="muted no-print">Outcome recorded: {attempt.outcome}. {attempt.reason}</p>
        )}
      </div>
    </div>,
    document.body,
  );
}

// --- step 1: the checklist -----------------------------------------------------------------------------

interface ChecklistProps {
  requested: RequestedSettings;
  busy: boolean;
  onConfirm: (confirmed: ConfirmedSettings) => void;
}

function SettingsChecklist({ requested, busy, onConfirm }: ChecklistProps) {
  const settings = requested.settings!;
  const missing = new Set<SettingName>(requested.missing);
  const [ticked, setTicked] = useState<Record<SettingName, boolean>>({ paper: false, colour: false, sides: false, copies: false });
  const [paper, setPaper] = useState("");
  const [colour, setColour] = useState<ColourChoice | "">("");
  const [sides, setSides] = useState<SidesChoice | "">("");

  const values = {
    paper: settings.paper ?? paper.trim(),
    colour: settings.colour ?? colour,
    sides: settings.sides ?? sides,
  };
  const chosenOk = Boolean(values.paper) && values.paper.length <= PAPER_MAX_LENGTH && Boolean(values.colour) && Boolean(values.sides);
  const allTicked = Object.values(ticked).every(Boolean);

  function tick(name: SettingName) {
    return (
      <input
        type="checkbox"
        checked={ticked[name]}
        disabled={busy}
        onChange={(event) => setTicked((current) => ({ ...current, [name]: event.target.checked }))}
      />
    );
  }

  return (
    <section className="print-checklist no-print" aria-labelledby="print-checklist-title">
      <h3 id="print-checklist-title">1. Check the printer settings</h3>
      <p className="muted">
        {requested.source === "order_line" && requested.line
          ? `From order line ${requested.line.line_no}: ${requested.line.description}.`
          : "From the customer's phone order."}{" "}
        Tick each setting once the printer is set to it. PrintFlow cannot see the printer: your check is recorded.
      </p>
      <ul className="print-checklist__items">
        <li>
          {missing.has("paper") ? (
            <div className="field">
              <label htmlFor="print-paper">Paper (not on the order line: choose it)</label>
              <input id="print-paper" value={paper} maxLength={PAPER_MAX_LENGTH} disabled={busy} onChange={(event) => setPaper(event.target.value)} />
            </div>
          ) : null}
          <label className="checkbox">
            {tick("paper")} Paper: <strong>{values.paper || "—"}</strong>
          </label>
        </li>
        <li>
          {missing.has("colour") ? (
            <div className="field">
              <label htmlFor="print-colour">Colour (not on the order line: choose it)</label>
              <select id="print-colour" value={colour} disabled={busy} onChange={(event) => setColour(event.target.value as ColourChoice | "")}>
                <option value="">Choose…</option>
                <option value="black_white">{COLOUR_LABELS.black_white}</option>
                <option value="colour">{COLOUR_LABELS.colour}</option>
              </select>
            </div>
          ) : null}
          <label className="checkbox">
            {tick("colour")} Colour: <strong>{values.colour ? COLOUR_LABELS[values.colour] : "—"}</strong>
          </label>
        </li>
        <li>
          {missing.has("sides") ? (
            <div className="field">
              <label htmlFor="print-sides">Sides (not on the order line: choose them)</label>
              <select id="print-sides" value={sides} disabled={busy} onChange={(event) => setSides(event.target.value as SidesChoice | "")}>
                <option value="">Choose…</option>
                <option value="single">{SIDES_LABELS.single}</option>
                <option value="double">{SIDES_LABELS.double}</option>
              </select>
            </div>
          ) : null}
          <label className="checkbox">
            {tick("sides")} Sides: <strong>{values.sides ? SIDES_LABELS[values.sides] : "—"}</strong>
          </label>
        </li>
        <li>
          <label className="checkbox">
            {tick("copies")} Copies: <strong>{settings.copies}</strong> (set in the Windows print dialog)
          </label>
        </li>
      </ul>
      {settings.extras.length > 0 && (
        <p className="print-settings__extra">
          <AlertTriangle aria-hidden="true" size={16} /> After printing (manual, not a printer setting):{" "}
          <strong>{settings.extras.join(", ")}</strong>
        </p>
      )}
      <div className="button-row">
        <button
          type="button"
          className="button button--icon"
          disabled={busy || !allTicked || !chosenOk}
          onClick={() =>
            onConfirm({
              paper: values.paper,
              colour: values.colour as ColourChoice,
              sides: values.sides as SidesChoice,
              copies: settings.copies,
              chosen_by_staff: requested.missing,
            })
          }
        >
          <Printer aria-hidden="true" size={16} />
          {busy ? "Preparing…" : "Prepare print"}
        </button>
      </div>
    </section>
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
    <section className="print-checklist no-print" aria-label="Choose the order line">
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
