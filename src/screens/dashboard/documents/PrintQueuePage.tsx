import { AlertTriangle, ChevronRight, Eye, FileText, Gauge, Printer, RefreshCw } from "lucide-react";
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
import { Empty } from "../../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { PageActions } from "../../../dashboard/PageActions";
import { DocumentPreview } from "./DocumentPreview";
import { PrintDocumentDialog } from "./PrintDocumentDialog";
import { PrinterCounterPanel } from "./PrinterCounterPanel";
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
  const [chosen, setChosen] = useState<string | null>(null);
  // T4: type in the printer's page counter.
  const [counterOpen, setCounterOpen] = useState(false);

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

  const selected = items?.find((item) => item.document.id === chosen) ?? items?.[0] ?? null;
  const canPrint = currentEmployee.permissions.includes("printing.run");

  return (
    <>
      <PageActions>
        {canPrint && mode === "print-queue" && (
          <button type="button" className="button button--secondary" aria-expanded={counterOpen} onClick={() => setCounterOpen((open) => !open)}>
            <Gauge aria-hidden="true" size={16} />
            Printer counter
          </button>
        )}
        <button type="button" className="button button--secondary" onClick={() => setReloadCount((count) => count + 1)}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
      </PageActions>
      {loadError && <FormError error={loadError} />}
      {counterOpen && canPrint && <PrinterCounterPanel explain={explain} onClose={() => setCounterOpen(false)} />}

      <div className="workspace">
        <section className="panel panel--flush">
          <header className="panel__header">
            <div>
              <h2>{mode === "documents" ? "Order documents" : "Print queue"}</h2>
              <p className="muted">{items ? plural(items.length, "document") : "Loading…"}</p>
            </div>
          </header>
          {items !== null && items.length === 0 && <Empty title="No order documents yet" text="Files added to orders appear here, ready to prepare and print." />}
          {items && items.length > 0 && (
            <ul className="queue">
              {items.map((item) => (
                <li key={item.document.id}>
                  <button type="button" className="queue__item" aria-pressed={item.document.id === selected?.document.id} onClick={() => setChosen(item.document.id)}>
                    <FileText size={18} aria-hidden="true" className="queue__icon" />
                    <span className="queue__text">
                      <span className="queue__title">{item.document.name}</span>
                      <span className="queue__detail">
                        {item.order_number} · {preparationLabel(item.document)}
                        {item.attempts[0] ? ` · ${item.attempts[0].outcome === "pending" ? "printing" : item.attempts[0].outcome}` : ""}
                      </span>
                    </span>
                    <ChevronRight size={15} aria-hidden="true" className="queue__icon" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <div className="workspace__detail">
          {items === null && !loadError && (
            <section className="panel">
              <p className="muted">Loading order documents…</p>
            </section>
          )}
          {selected && (
            <QueueDetail
              item={selected}
              canPrint={canPrint}
              explain={explain}
              onPreview={() => setPreviewing(selected)}
              onPrint={() => setPrinting(selected)}
              onUpdated={() => setReloadCount((count) => count + 1)}
            />
          )}
        </div>
      </div>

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
    </>
  );
}

/** The chosen document: its details, Preview and Print, and every print attempt. */
function QueueDetail({
  item,
  canPrint,
  explain,
  onPreview,
  onPrint,
  onUpdated,
}: {
  item: PrintQueueItem;
  canPrint: boolean;
  explain: (error: unknown) => ErrorView;
  onPreview: () => void;
  onPrint: () => void;
  onUpdated: () => void;
}) {
  const document = item.document;
  const latest = item.attempts[0];
  return (
    <>
      <section className="panel">
        <header className="panel__header panel__header--plain">
          <div>
            <h2 className="document-name">{document.name}</h2>
            <p className="muted">
              {item.order_number} · {item.order_status_label}
            </p>
          </div>
          <span className={preparationClass(document)}>{preparationLabel(document)}</span>
        </header>
        <dl className="facts">
          <div>
            <dt>File</dt>
            <dd>
              {document.type_label}, {formatBytes(document.size_bytes)}
              {document.page_count ? `, ${plural(document.page_count, "page")}` : ""}
            </dd>
          </div>
          <div>
            <dt>Added</dt>
            <dd>
              {formatDateTime(document.uploaded_at)} by {document.uploaded_by?.full_name ?? "Customer (portal)"}
            </dd>
          </div>
          <div className="facts__wide">
            <dt>Print settings</dt>
            <dd>
              <QueueLine document={document} />
              {!document.print_settings && "—"}
            </dd>
          </div>
          <div className="facts__wide">
            <dt>Latest print attempt</dt>
            <dd>
              {latest ? (
                <>
                  <span className={`badge ${latest.outcome === "failed" ? "badge--error" : latest.outcome === "printed" ? "badge--ok" : "badge--info"}`}>
                    {latest.outcome === "pending" ? "In progress" : latest.outcome}
                  </span>{" "}
                  <span className="muted">
                    {formatDateTime(latest.submitted_at ?? latest.created_at)}
                    {latest.printer_name ? ` · ${latest.printer_name}` : ""}
                    {latest.reason ? ` · ${latest.reason}` : ""}
                  </span>
                </>
              ) : (
                <span className="muted">No print attempts</span>
              )}
            </dd>
          </div>
        </dl>
        {document.preparation_error && (
          <p className="queue-error">
            <AlertTriangle aria-hidden="true" size={14} /> {document.preparation_error}
          </p>
        )}
        <div className="panel__footer">
          <div className="button-row">
            {hasPrintFile(document) && canPrint && (
              <button type="button" className="button button--icon" onClick={onPrint}>
                <Printer aria-hidden="true" size={16} /> Print document
              </button>
            )}
            {document.preview_pages > 0 && (
              <button type="button" className="button button--secondary button--icon" onClick={onPreview}>
                <Eye aria-hidden="true" size={16} /> Preview
              </button>
            )}
          </div>
          <p className="muted">
            Print opens the Windows print dialog with the customer's settings. Each attempt is recorded, and a job is not marked Printed until staff confirm the result.
          </p>
        </div>
      </section>

      <section className="panel">
        <h2>Print history</h2>
        {item.attempts.length === 0 ? (
          <p className="muted">No print attempts yet.</p>
        ) : (
          <ul className="print-history print-history--open">
            {item.attempts.map((attempt) => (
              <li key={attempt.id}>
                <strong>{attempt.outcome}</strong> · {formatDateTime(attempt.created_at)} · {attempt.employee.full_name ?? "Staff"}
                {attempt.printer_name ? ` · ${attempt.printer_name}` : ""}
                {attempt.reason ? ` · ${attempt.reason}` : ""}
                {(attempt.print_kind === "reprint" || attempt.reprint_reason) && (
                  <span className="badge badge--small">Free reprint{attempt.reprint_reason ? `: ${attempt.reprint_reason}` : ""}</span>
                )}
                <br />
                <span className="muted">
                  {attempt.settings
                    ? `Confirmed: ${describeSettings(attempt.settings)}${attempt.settings.extras.length ? `, then ${attempt.settings.extras.join(", ")}` : ""}`
                    : "Settings not recorded"}
                </span>
                {["pending", "submitted"].includes(attempt.outcome) && <AttemptResolution attempt={attempt} explain={explain} onUpdated={onUpdated} />}
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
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
      {requested.state === "line_removed"
        ? "Its order line was removed: choose another line"
        : requested.state === "pages_mismatch"
          ? "Its pages differ from the order line's pages: correct the line first"
          : "Not linked to an order line"}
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
