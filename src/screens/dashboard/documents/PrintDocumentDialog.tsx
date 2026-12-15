import { invoke } from "@tauri-apps/api/core";
import { AlertTriangle, Printer, X } from "lucide-react";
import { createPortal } from "react-dom";
import { useEffect, useState } from "react";

import {
  confirmPrintOutcome,
  createPrintAttempt,
  downloadAttemptFile,
  reportPrintSubmission,
  type PrintAttempt,
} from "../../../api/documents";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";

interface Props {
  documentId: string;
  name: string;
  orderNumber: string;
  explain: (error: unknown) => ErrorView;
  onClose: () => void;
}

interface SpoolerSubmission {
  printer_name: string;
  job_id: number;
}

export function PrintDocumentDialog({ documentId, name, orderNumber, explain, onClose }: Props) {
  const [attempt, setAttempt] = useState<PrintAttempt | null>(null);
  const [fileUrl, setFileUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [printing, setPrinting] = useState(false);
  const [dialogClosed, setDialogClosed] = useState(false);
  const [failureReason, setFailureReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    let url: string | null = null;
    async function prepare() {
      try {
        const created = await createPrintAttempt(documentId);
        if (!active) {
          await confirmPrintOutcome(created.id, "cancelled", "Print window closed before handoff.");
          return;
        }
        setAttempt(created);
        const file = await downloadAttemptFile(created.id);
        url = URL.createObjectURL(file);
        if (active) setFileUrl(url);
        else URL.revokeObjectURL(url);
      } catch (caught) {
        if (active) setError(explain(caught));
      } finally {
        if (active) setLoading(false);
      }
    }
    void prepare();
    return () => {
      active = false;
      document.body.classList.remove("printing-document");
      if (url) URL.revokeObjectURL(url);
    };
  }, [documentId, explain]);

  useEffect(() => {
    document.body.classList.add("printing-document");
    return () => document.body.classList.remove("printing-document");
  }, []);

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
      setMessage(`Recorded as ${outcome}.`);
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
  return createPortal(
    <div className="print-document-overlay" role="dialog" aria-modal="true" aria-labelledby="print-dialog-title">
      <div className="print-document-dialog">
        <header className="print-document-dialog__header no-print">
          <div>
            <h2 id="print-dialog-title">Print document</h2>
            <p className="muted">{orderNumber} · {name}</p>
          </div>
          <button type="button" className="button button--secondary button--small button--icon" onClick={() => void close()} disabled={printing}>
            <X aria-hidden="true" size={14} />
            Close
          </button>
        </header>
        <FormError error={error} />
        {message && <Notice>{message}</Notice>}
        {loading && <p className="muted no-print">Verifying the prepared PDF…</p>}
        {!loading && fileUrl && (
          <>
            <iframe className="print-document-dialog__pdf" title={`Prepared PDF: ${name}`} src={fileUrl} />
            {attempt && !dialogClosed && (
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
