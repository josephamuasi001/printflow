import { AlertTriangle, Eye, Printer, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import {
  confirmPrintOutcome,
  describeSettings,
  hasPrintFile,
  isPreparing,
  listPrintQueue,
  reportPrintSubmission,
  type DocumentRecord,
  type PrintAttempt,
  type PrintQueueItem,
} from "../../../api/documents";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { DocumentPreview } from "./DocumentPreview";
import { PrintDocumentDialog } from "./PrintDocumentDialog";
import { formatBytes } from "../../../utils/files";
import { formatDateTime, plural } from "../../../utils/format";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
  mode: "documents" | "print-queue";
}

const REFRESH_MS = 3000;

function preparationLabel(document: DocumentRecord): string {
  if (document.preparation_error) return "Failed";
  if (isPreparing(document)) return "Preparing";
  if (hasPrintFile(document)) return "Ready";
  return "Unprepared";
}

function preparationClass(document: DocumentRecord): string {
  const label = preparationLabel(document);
  if (label === "Ready") return "badge badge--ok";
  if (label === "Preparing") return "badge badge--info";
  if (label === "Failed") return "badge badge--error";
  return "badge badge--warn";
}

export function PrintQueuePage({ currentEmployee, refreshMe, mode }: Props) {
  const [items, setItems] = useState<PrintQueueItem[] | null>(null);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  const [previewing, setPreviewing] = useState<PrintQueueItem | null>(null);
  const [printing, setPrinting] = useState<PrintQueueItem | null>(null);
  const [reloadCount, setReloadCount] = useState(0);

  const explain = useCallback(
    (error: unknown): ErrorView => {
      if (error instanceof ApiError && error.status === 403 && error.code === "forbidden") {
        void refreshMe();
      }
      return describeError(error);
    },
    [refreshMe],
  );

  const load = useCallback(async () => {
    try {
      setItems(await listPrintQueue());
      setLoadError(null);
    } catch (caught) {
      setLoadError(explain(caught));
    }
  }, [explain]);

  useEffect(() => {
    void load();
  }, [load, reloadCount]);

  const preparing = items?.some((item) => isPreparing(item.document)) ?? false;
  useEffect(() => {
    if (!preparing) return undefined;
    const timer = window.setTimeout(() => setReloadCount((count) => count + 1), REFRESH_MS);
    return () => window.clearTimeout(timer);
  }, [preparing, reloadCount]);

  return (
    <section className="panel">
      <div className="section-heading">
        <h2>{mode === "documents" ? "Order documents" : "Order-linked print queue"}</h2>
        <button type="button" className="button button--secondary button--icon" onClick={() => setReloadCount((count) => count + 1)}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
      </div>
      <p className="muted">
        Only separately prepared PDFs can be printed. Print opens the Windows dialog; each attempt is recorded separately.
        A submitted job is not marked Printed until staff confirm the result.
      </p>
      {loadError && <FormError error={loadError} />}
      {items === null && !loadError && <p className="muted">Loading order documents…</p>}
      {items !== null && items.length === 0 && <p className="muted">No order documents yet.</p>}
      {items && items.length > 0 && (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">Order</th>
                <th scope="col">Document</th>
                <th scope="col">Preparation</th>
                <th scope="col">Latest print attempt</th>
                <th scope="col">History</th>
                <th scope="col"><span className="visually-hidden">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const document = item.document;
                const latest = item.attempts[0];
                return (
                  <tr key={document.id}>
                    <td>
                      <strong className="nowrap">{item.order_number}</strong>
                      <span className="muted"> {item.order_status_label}</span>
                    </td>
                    <td>
                      <strong className="document-name">{document.name}</strong>
                      <span className="muted">
                        {" "}{document.type_label}, {formatBytes(document.size_bytes)}
                        {document.page_count ? `, ${plural(document.page_count, "page")}` : ""}
                      </span>
                      <span className="muted queue-meta">Added {formatDateTime(document.uploaded_at)} by {document.uploaded_by?.full_name ?? "Customer (portal)"}</span>
                      <QueueLine document={document} />
                      {document.preparation_error && (
                        <span className="queue-error"><AlertTriangle aria-hidden="true" size={14} /> {document.preparation_error}</span>
                      )}
                    </td>
                    <td><span className={preparationClass(document)}>{preparationLabel(document)}</span></td>
                    <td>
                      {latest ? (
                        <>
                          <span className={`badge ${latest.outcome === "failed" ? "badge--error" : latest.outcome === "printed" ? "badge--ok" : "badge--info"}`}>
                            {latest.outcome === "pending" ? "In progress" : latest.outcome}
                          </span>
                          <span className="muted">{formatDateTime(latest.submitted_at ?? latest.created_at)}</span>
                          {latest.printer_name && <span className="muted">{latest.printer_name}</span>}
                          {latest.reason && <span className="muted">{latest.reason}</span>}
                        </>
                      ) : <span className="muted">No print attempts</span>}
                    </td>
                    <td>
                      {item.attempts.length === 0 ? <span className="muted">—</span> : (
                        <details className="print-history">
                          <summary>{plural(item.attempts.length, "attempt")}</summary>
                          <ul>
                            {item.attempts.map((attempt) => (
                              <li key={attempt.id}>
                                <strong>{attempt.outcome}</strong> · {formatDateTime(attempt.created_at)} · {attempt.employee.full_name ?? "Staff"}
                                {attempt.printer_name ? ` · ${attempt.printer_name}` : ""}
                                {attempt.reason ? ` · ${attempt.reason}` : ""}
                                <br />
                                <span className="muted">
                                  {attempt.settings
                                    ? `Confirmed: ${describeSettings(attempt.settings)}${attempt.settings.extras.length ? `, then ${attempt.settings.extras.join(", ")}` : ""}`
                                    : "Settings not recorded"}
                                </span>
                                {["pending", "submitted"].includes(attempt.outcome) && (
                                  <AttemptResolution
                                    attempt={attempt}
                                    explain={explain}
                                    onUpdated={() => setReloadCount((count) => count + 1)}
                                  />
                                )}
                              </li>
                            ))}
                          </ul>
                        </details>
                      )}
                    </td>
                    <td className="table__actions">
                      <div className="button-row button-row--tight">
                        {document.preview_pages > 0 && (
                          <button
                            type="button"
                            className="button button--secondary button--small button--icon"
                            onClick={() => setPreviewing(item)}
                          >
                            <Eye aria-hidden="true" size={14} /> Preview
                          </button>
                        )}
                        {hasPrintFile(document) && currentEmployee.permissions.includes("printing.run") && (
                          <button
                            type="button"
                            className="button button--small button--icon"
                            onClick={() => setPrinting(item)}
                          >
                            <Printer aria-hidden="true" size={14} /> Print
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {previewing && (
        <DocumentPreview
          key={previewing.document.id}
          documentId={previewing.document.id}
          name={previewing.document.name}
          pages={previewing.document.preview_pages}
          pageCount={previewing.document.page_count}
          explain={explain}
          onClose={() => setPreviewing(null)}
        />
      )}
      {printing && (
        <PrintDocumentDialog
          key={printing.document.id}
          documentId={printing.document.id}
          name={printing.document.name}
          orderId={printing.document.order_id ?? ""}
          orderNumber={printing.order_number}
          canLink={currentEmployee.permissions.includes("documents.manage")}
          explain={explain}
          onClose={() => {
            setPrinting(null);
            setReloadCount((count) => count + 1);
          }}
        />
      )}
    </section>
  );
}

/** The file's order line and printer settings, or why it cannot be printed yet. */
function QueueLine({ document }: { document: DocumentRecord }) {
  const requested = document.print_settings;
  if (!requested) return null;
  if (requested.state === "ready" && requested.settings) {
    return (
      <span className="document-line">
        {requested.line ? `Line ${requested.line.line_no}` : "Customer's phone order"} · {describeSettings(requested.settings)}
        {requested.settings.extras.length > 0 && ` · then ${requested.settings.extras.join(", ")}`}
      </span>
    );
  }
  return (
    <span className="document-line document-line--warn">
      <AlertTriangle aria-hidden="true" size={14} />
      {requested.state === "line_removed" ? "Its order line was removed: choose another line" : "Not linked to an order line"}
    </span>
  );
}

interface AttemptResolutionProps {
  attempt: PrintAttempt;
  explain: (error: unknown) => ErrorView;
  onUpdated: () => void;
}

function AttemptResolution({ attempt, explain, onUpdated }: AttemptResolutionProps) {
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function update(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      onUpdated();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="print-history__actions">
      {attempt.outcome === "pending" && (
        <button
          type="button"
          className="button button--secondary button--small"
          disabled={busy}
          onClick={() => void update(() => reportPrintSubmission(attempt.id, null, true))}
        >
          Record Windows submission
        </button>
      )}
      {attempt.outcome === "submitted" && (
        <button
          type="button"
          className="button button--secondary button--small"
          disabled={busy}
          onClick={() => void update(() => confirmPrintOutcome(attempt.id, "printed"))}
        >
          Confirm printed
        </button>
      )}
      <button
        type="button"
        className="button button--secondary button--small"
        disabled={busy}
        onClick={() => void update(() => confirmPrintOutcome(attempt.id, "cancelled"))}
      >
        Cancelled
      </button>
      <label className="field">
        <span>Failure reason</span>
        <input value={reason} maxLength={500} onChange={(event) => setReason(event.target.value)} />
      </label>
      <button
        type="button"
        className="button button--danger button--small"
        disabled={busy}
        onClick={() => void update(() => confirmPrintOutcome(attempt.id, "failed", reason))}
      >
        Record failure
      </button>
      {error && <FormError error={error} />}
    </div>
  );
}
