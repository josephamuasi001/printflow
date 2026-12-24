import { AlertTriangle, Download, Eye, FilePen, FileUp, Link2, Printer, RefreshCw, ShieldCheck, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import {
  ACCEPTED_EXTENSIONS,
  describeSettings,
  downloadOriginal,
  hasPrintFile,
  isConvertingOffice,
  isPreparing,
  linkDocumentLine,
  listDocuments,
  MAX_FILE_BYTES,
  needsOfficePreparation,
  officeFailure,
  officeProgram,
  REASON_MAX_LENGTH,
  removeDocument,
  retryPreparation,
  uploadDocument,
  verifyDocument,
  type DocumentRecord,
} from "../../../api/documents";
import type { OrderLine } from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatBytes, saveFile } from "../../../utils/files";
import { formatDateTime, plural } from "../../../utils/format";
import { DocumentPreview } from "./DocumentPreview";
import { attachEditedPdf, openInOffice, type OfficeResult } from "./officeFiles";
import { PrintDocumentDialog } from "./PrintDocumentDialog";

interface Props {
  orderId: string;
  orderNumber: string;
  /** The order is received, in progress or ready for pickup. */
  orderIsOpen: boolean;
  /** documents.manage: upload, remove, retry preparation. */
  canManage: boolean;
  /** T3: may add files to this order (documents.manage, or a cashier on their own desk order). */
  canAttach?: boolean;
  canPrint: boolean;
  /** The order's lines: every new file is linked to the active line it is printed for. */
  lines: OrderLine[];
  explain: (error: unknown) => ErrorView;
  /** Something staff did here may change the order's stage (G4): reload it. */
  onChanged?: () => void;
  /** Changes when a file was printed elsewhere on the order screen: load again. */
  refreshKey?: number;
}

const POLL_MS = 3000;

const STATUS_BADGES: Record<string, string> = {
  ready: "badge badge--ok",
  pending_conversion: "badge badge--info",
  needs_preparation: "badge badge--warn",
  conversion_failed: "badge badge--error",
};

/**
 * An order's documents (Phase 7) and explicit print action (Phase 8). The backend checks every upload in a
 * separate process, keeps the original unchanged and prepares print-ready
 * PDFs and previews in the background; this panel refreshes itself while
 * that runs. Nothing is printed or opened automatically.
 *
 * Phase 12 M5: staff choose the order line before adding files, and each
 * row shows its line and printer settings. Older files without a line say
 * so, and staff choose one; nothing is guessed.
 *
 * Portal P3: an Office file is opened as a working copy in Word, Excel or
 * PowerPoint (the original never changes); staff save it as PDF and attach
 * that PDF, which becomes its print file. Printing still happens here.
 */
export function DocumentsPanel({ orderId, orderNumber, orderIsOpen, canManage, canAttach = canManage, canPrint, lines, explain, onChanged, refreshKey = 0 }: Props) {
  const [documents, setDocuments] = useState<DocumentRecord[] | null>(null);
  const [showRemoved, setShowRemoved] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState<DocumentRecord | null>(null);
  const [printing, setPrinting] = useState<DocumentRecord | null>(null);
  const [removing, setRemoving] = useState<DocumentRecord | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const activeLines = lines.filter((line) => line.removed_at === null);
  const onlyLine = activeLines.length === 1 ? activeLines[0].id : "";
  const [uploadLine, setUploadLine] = useState(onlyLine);
  const lineChoice = activeLines.some((line) => line.id === uploadLine) ? uploadLine : onlyLine;
  // Line changes (copies, removal) change what each file shows: load again.
  const linesKey = lines.map((line) => `${line.id}:${line.copies}:${line.colour_mode}:${line.removed_at ?? ""}`).join("|");

  const load = useCallback(async () => {
    try {
      setDocuments(await listDocuments(orderId, showRemoved));
    } catch (caught) {
      setError(explain(caught));
    }
  }, [orderId, showRemoved, explain, linesKey, refreshKey]); // linesKey/refreshKey: reload when the order changes

  useEffect(() => {
    void load();
  }, [load]);

  // While a document is being prepared, look again every few seconds.
  const preparing = documents?.some(isPreparing) ?? false;
  // A file finished preparing: it may now be the next one to print.
  const wasPreparing = useRef(false);
  useEffect(() => {
    if (wasPreparing.current && !preparing) onChanged?.();
    wasPreparing.current = preparing;
  }, [preparing, onChanged]);
  useEffect(() => {
    if (!preparing) return undefined;
    const timer = window.setTimeout(() => void load(), POLL_MS);
    return () => window.clearTimeout(timer);
  }, [preparing, documents, load]);

  async function upload(files: FileList) {
    setError(null);
    setMessage(null);
    const problems: string[] = [];
    let added = 0;
    for (const file of Array.from(files)) {
      if (file.size > MAX_FILE_BYTES) {
        problems.push(`${file.name}: larger than ${MAX_FILE_BYTES / (1024 * 1024)} MB.`);
        continue;
      }
      setUploading(file.name);
      try {
        await uploadDocument(orderId, lineChoice, file);
        added += 1;
      } catch (caught) {
        problems.push(`${file.name}: ${explain(caught).message}`);
      }
    }
    setUploading(null);
    if (input.current) input.current.value = "";
    if (added) setMessage(`${plural(added, "file")} added.`);
    if (problems.length) setError({ message: "Some files were not accepted.", items: problems });
    await load();
    if (added) onChanged?.();
  }

  async function run(document: DocumentRecord, action: () => Promise<unknown>, done?: string) {
    setBusyId(document.id);
    setError(null);
    setMessage(null);
    try {
      await action();
      if (done) setMessage(done);
      await load();
      onChanged?.();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
  }

  // Portal P3: the shared helpers say what happened; show it like any action.
  async function office(document: DocumentRecord, action: () => Promise<OfficeResult>) {
    let refused: string | null = null;
    await run(document, async () => {
      const result = await action();
      if (result.ok) setMessage(result.message);
      else refused = result.message;
    });
    if (refused) setError({ message: refused, items: [] });
  }

  async function check(document: DocumentRecord) {
    setBusyId(document.id);
    setError(null);
    setMessage(null);
    try {
      const result = await verifyDocument(document.id);
      if (result.ok) {
        setMessage(`${document.name}: the stored file is intact.`);
      } else {
        setError({
          message:
            result.result === "missing"
              ? `${document.name}: the stored file is missing. Upload the file again.`
              : `${document.name}: the stored file has changed since it was uploaded and must not be used. Upload the file again.`,
          items: [],
        });
      }
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
  }

  const visible = documents ?? [];

  return (
    <section className="panel">
      <div className="section-heading">
        <h2>Documents</h2>
        {canAttach && orderIsOpen && (
          <div className="document-upload">
            <div className="field">
              <label htmlFor={`upload-line-${orderId}`}>For line</label>
              <select
                id={`upload-line-${orderId}`}
                value={lineChoice}
                disabled={uploading !== null}
                onChange={(event) => setUploadLine(event.target.value)}
              >
                <option value="">Choose the line…</option>
                {activeLines.map((line) => (
                  <option key={line.id} value={line.id}>
                    {line.line_no}. {line.description}
                  </option>
                ))}
              </select>
            </div>
            <input
              ref={input}
              id={`upload-${orderId}`}
              className="visually-hidden"
              type="file"
              multiple
              accept={ACCEPTED_EXTENSIONS}
              disabled={uploading !== null || !lineChoice}
              onChange={(event) => {
                if (event.target.files?.length) void upload(event.target.files);
              }}
            />
            <label
              htmlFor={`upload-${orderId}`}
              className={lineChoice ? "button button--icon" : "button button--icon button--disabled"}
              aria-disabled={!lineChoice}
            >
              <Upload aria-hidden="true" size={16} />
              Add files
            </label>
          </div>
        )}
      </div>
      <p className="muted">
        PDF, pictures, Word, Excel, PowerPoint, RTF or text, up to {MAX_FILE_BYTES / (1024 * 1024)} MB each. PDFs
        are copied into a verified print file; pictures and text files are turned into PDFs automatically; Office files
        must be prepared by staff. Choose the order line first: it says how the files are printed.
      </p>
      {uploading && <Notice>Uploading and checking {uploading}…</Notice>}
      {message && <Notice>{message}</Notice>}
      <FormError error={error} />

      {documents === null && !error && <p className="muted">Loading documents…</p>}
      {documents !== null && visible.length === 0 && <p className="muted">No documents yet.</p>}
      {visible.length > 0 && (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">File</th>
                <th scope="col">Status</th>
                <th scope="col">Added</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {visible.map((document) => (
                <tr key={document.id} className={document.removed ? "table__row--inactive" : undefined}>
                  <td>
                    <strong className="document-name">{document.name}</strong>
                    <span className="muted">
                      {" "}
                      {document.type_label}, {formatBytes(document.size_bytes)}
                      {document.page_count ? `, ${plural(document.page_count, "page")}` : ""}
                    </span>
                    <DocumentLine
                      document={document}
                      lines={activeLines}
                      canLink={canManage && orderIsOpen && !document.removed}
                      busy={busyId === document.id}
                      onLink={(lineId) =>
                        void run(document, () => linkDocumentLine(document.id, lineId), `${document.name} is linked to its line.`)
                      }
                    />
                    {canManage && orderIsOpen && needsOfficePreparation(document) && (
                      <OfficePreparation
                        document={document}
                        busy={busyId === document.id}
                        onOpen={() => void office(document, () => openInOffice(document))}
                        onAttach={(file) => void office(document, () => attachEditedPdf(document, file))}
                      />
                    )}
                    {document.removed && (
                      <p className="muted">
                        Removed by {document.removed_by?.full_name ?? "—"} ({formatDateTime(document.removed_at)}):{" "}
                        {document.removal_reason}
                      </p>
                    )}
                  </td>
                  <td>
                    <span className={document.preparation_error ? "badge badge--error" : STATUS_BADGES[document.status] ?? "badge"}>
                      {document.preparation_error
                        ? "Preparation failed"
                        : isConvertingOffice(document)
                          ? `Converting with ${officeProgram(document)}…`
                          : isPreparing(document)
                            ? "Preparing…"
                            : document.status_label}
                    </span>
                    {document.preparation_error && <p className="muted">Reason: {document.preparation_error}</p>}
                  </td>
                  <td>
                    {formatDateTime(document.uploaded_at)}
                    <br />
                    <span className="muted">{document.uploaded_by?.full_name ?? "Customer (portal)"}</span>
                  </td>
                  <td className="table__actions">
                    <DocumentActions
                      document={document}
                      busy={busyId === document.id}
                      canRemove={canManage && orderIsOpen && !document.removed}
                      canRetry={canManage && document.preparation_error !== null && !document.removed}
                      canPrint={canPrint && hasPrintFile(document) && !document.removed}
                      onPreview={() => setPreviewing(document)}
                      onPrint={() => setPrinting(document)}
                      onOriginal={() => void run(document, async () => saveFile(await downloadOriginal(document.id), document.name))}
                      onCheck={() => void check(document)}
                      onRetry={() => void run(document, () => retryPreparation(document.id), `${document.name} is queued again.`)}
                      onRemove={() => setRemoving(document)}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <label className="checkbox">
        <input type="checkbox" checked={showRemoved} onChange={(event) => setShowRemoved(event.target.checked)} />
        Show removed documents
      </label>

      {removing && (
        <RemoveConfirm
          document={removing}
          explain={explain}
          onCancel={() => setRemoving(null)}
          onRemoved={async () => {
            setMessage(`${removing.name} removed.`);
            setRemoving(null);
            await load();
            onChanged?.();
          }}
        />
      )}
      {previewing && (
        <DocumentPreview
          key={previewing.id}
          documentId={previewing.id}
          name={previewing.name}
          pages={previewing.preview_pages}
          pageCount={previewing.page_count}
          explain={explain}
          onClose={() => setPreviewing(null)}
        />
      )}
      {printing && (
        <PrintDocumentDialog
          key={printing.id}
          documentId={printing.id}
          name={printing.name}
          orderId={orderId}
          orderNumber={orderNumber}
          canLink={canManage && orderIsOpen}
          explain={explain}
          onClose={() => {
            setPrinting(null);
            void load();
            onChanged?.();
          }}
        />
      )}
    </section>
  );
}

interface DocumentLineProps {
  document: DocumentRecord;
  lines: OrderLine[];
  canLink: boolean;
  busy: boolean;
  onLink: (lineId: string) => void;
}

/** The file's order line and printer settings; a way to (re)link it. */
function DocumentLine({ document, lines, canLink, busy, onLink }: DocumentLineProps) {
  const [editing, setEditing] = useState(false);
  const [choice, setChoice] = useState("");
  const requested = document.print_settings;
  if (!requested) return null;

  let summary: ReactNode;
  if (requested.state === "ready" && requested.settings) {
    const where = requested.line ? `Line ${requested.line.line_no}` : "Customer's phone order";
    summary = (
      <span className="document-line">
        {where} · {describeSettings(requested.settings)}
        {requested.settings.extras.length > 0 && ` · then ${requested.settings.extras.join(", ")}`}
        {requested.missing.length > 0 && <span className="muted"> (staff choose: {requested.missing.join(", ")})</span>}
      </span>
    );
  } else {
    summary = (
      <span className="document-line document-line--warn">
        <AlertTriangle aria-hidden="true" size={14} />
        {requested.state === "line_removed"
          ? `Its line (${requested.line?.line_no ?? "?"}) was removed: choose another line`
          : requested.state === "pages_mismatch"
            ? "Its pages differ from the line's pages: correct the line's pages and colour pages before printing"
            : "Not linked to an order line"}
      </span>
    );
  }

  const others = lines.filter((line) => line.id !== document.order_line_id);
  return (
    <div className="document-line__wrap">
      {summary}
      {canLink && others.length > 0 && !editing && (
        <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={() => setEditing(true)}>
          <Link2 aria-hidden="true" size={14} />
          {document.order_line_id ? "Change line" : "Choose line"}
        </button>
      )}
      {canLink && editing && (
        <span className="document-line__edit">
          <label className="visually-hidden" htmlFor={`line-${document.id}`}>
            Order line for {document.name}
          </label>
          <select id={`line-${document.id}`} value={choice} disabled={busy} onChange={(event) => setChoice(event.target.value)}>
            <option value="">Choose the line…</option>
            {others.map((line) => (
              <option key={line.id} value={line.id}>
                {line.line_no}. {line.description}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="button button--small"
            disabled={busy || !choice}
            onClick={() => {
              onLink(choice);
              setEditing(false);
              setChoice("");
            }}
          >
            Link
          </button>
          <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => setEditing(false)}>
            Cancel
          </button>
        </span>
      )}
    </div>
  );
}

interface OfficePreparationProps {
  document: DocumentRecord;
  busy: boolean;
  onOpen: () => void;
  onAttach: (file: File) => void;
  /** R2: put it back in PrintFlow's automatic conversion. */
  onRetry?: () => void;
}

/**
 * Shown only when PrintFlow could not convert an Office file itself (R2):
 * the reason, "Try converting again", and the manual way (Portal P3): open a
 * working copy in Word/Excel/PowerPoint, then attach the PDF saved from it.
 */
export function OfficePreparation({ document, busy, onOpen, onAttach, onRetry }: OfficePreparationProps) {
  const program = officeProgram(document) ?? "Office";
  const inputId = `prepared-pdf-${document.id}`;
  const reason = officeFailure(document);
  return (
    <div className="office-prep">
      {reason && (
        <p className="office-prep__reason">
          <AlertTriangle aria-hidden="true" size={14} /> {reason}
        </p>
      )}
      <p className="office-prep__steps">
        <strong>Prepare it by hand:</strong> open it in {program} (a copy; the customer's file never changes), check or
        edit it, choose File, Save As, PDF, then attach that PDF. Its pages are counted and, for a portal file, its line is
        priced from the customer's choices.
      </p>
      <div className="button-row button-row--tight">
        {onRetry && (
          <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={onRetry}>
            <RefreshCw aria-hidden="true" size={14} />
            Try converting again
          </button>
        )}
        <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={onOpen}>
          <FilePen aria-hidden="true" size={14} />
          Open in {program}
        </button>
        <input
          id={inputId}
          className="visually-hidden"
          type="file"
          accept=".pdf,application/pdf"
          disabled={busy}
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) onAttach(file);
          }}
        />
        <label
          htmlFor={inputId}
          className={busy ? "button button--small button--icon button--disabled" : "button button--small button--icon"}
          aria-disabled={busy}
        >
          <FileUp aria-hidden="true" size={14} />
          Attach edited PDF
        </label>
      </div>
    </div>
  );
}

interface ActionProps {
  document: DocumentRecord;
  busy: boolean;
  canRemove: boolean;
  canRetry: boolean;
  canPrint: boolean;
  onPreview: () => void;
  onPrint: () => void;
  onOriginal: () => void;
  onCheck: () => void;
  onRetry: () => void;
  onRemove: () => void;
}

export function DocumentActions(props: ActionProps) {
  const { document, busy } = props;
  return (
    <div className="button-row button-row--tight">
      {document.preview_pages > 0 && (
        <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={props.onPreview}>
          <Eye aria-hidden="true" size={14} />
          Preview
        </button>
      )}
      {props.canPrint && (
        <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={props.onPrint}>
          <Printer aria-hidden="true" size={14} />
          Print
        </button>
      )}
      <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={props.onOriginal}>
        <Download aria-hidden="true" size={14} />
        Original
      </button>
      <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={props.onCheck}>
        <ShieldCheck aria-hidden="true" size={14} />
        Check file
      </button>
      {props.canRetry && (
        <button type="button" className="button button--secondary button--small button--icon" disabled={busy} onClick={props.onRetry}>
          <RefreshCw aria-hidden="true" size={14} />
          Try again
        </button>
      )}
      {props.canRemove && (
        <button type="button" className="button button--danger button--small button--icon" disabled={busy} onClick={props.onRemove}>
          <Trash2 aria-hidden="true" size={14} />
          Remove
        </button>
      )}
    </div>
  );
}

function RemoveConfirm({
  document,
  explain,
  onCancel,
  onRemoved,
}: {
  document: DocumentRecord;
  explain: (error: unknown) => ErrorView;
  onCancel: () => void;
  onRemoved: () => Promise<void>;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await removeDocument(document.id, reason);
      await onRemoved();
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <form className="confirm" role="alertdialog" aria-labelledby="remove-document-title" onSubmit={submit} noValidate>
      <p id="remove-document-title">
        Remove <strong>{document.name}</strong> from this order? The file is kept safely, but it no longer belongs to
        the order.
      </p>
      <div className="field">
        <label htmlFor="remove-document-reason">Reason</label>
        <input
          id="remove-document-reason"
          value={reason}
          maxLength={REASON_MAX_LENGTH}
          onChange={(event) => setReason(event.target.value)}
          required
        />
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button button--danger" disabled={busy}>
          {busy ? "Removing…" : "Remove document"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
