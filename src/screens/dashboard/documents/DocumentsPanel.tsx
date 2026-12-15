import { Download, Eye, Printer, RefreshCw, ShieldCheck, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import {
  ACCEPTED_EXTENSIONS,
  downloadOriginal,
  hasPrintFile,
  isPreparing,
  listDocuments,
  MAX_FILE_BYTES,
  REASON_MAX_LENGTH,
  removeDocument,
  retryPreparation,
  uploadDocument,
  verifyDocument,
  type DocumentRecord,
} from "../../../api/documents";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatBytes, saveFile } from "../../../utils/files";
import { formatDateTime, plural } from "../../../utils/format";
import { DocumentPreview } from "./DocumentPreview";
import { PrintDocumentDialog } from "./PrintDocumentDialog";

interface Props {
  orderId: string;
  orderNumber: string;
  /** The order is received, in progress or ready for pickup. */
  orderIsOpen: boolean;
  /** documents.manage: upload, remove, retry preparation. */
  canManage: boolean;
  canPrint: boolean;
  explain: (error: unknown) => ErrorView;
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
 */
export function DocumentsPanel({ orderId, orderNumber, orderIsOpen, canManage, canPrint, explain }: Props) {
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

  const load = useCallback(async () => {
    try {
      setDocuments(await listDocuments(orderId, showRemoved));
    } catch (caught) {
      setError(explain(caught));
    }
  }, [orderId, showRemoved, explain]);

  useEffect(() => {
    void load();
  }, [load]);

  // While a document is being prepared, look again every few seconds.
  const preparing = documents?.some(isPreparing) ?? false;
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
        await uploadDocument(orderId, file);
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
  }

  async function run(document: DocumentRecord, action: () => Promise<unknown>, done?: string) {
    setBusyId(document.id);
    setError(null);
    setMessage(null);
    try {
      await action();
      if (done) setMessage(done);
      await load();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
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
        {canManage && orderIsOpen && (
          <>
            <input
              ref={input}
              id={`upload-${orderId}`}
              className="visually-hidden"
              type="file"
              multiple
              accept={ACCEPTED_EXTENSIONS}
              disabled={uploading !== null}
              onChange={(event) => {
                if (event.target.files?.length) void upload(event.target.files);
              }}
            />
            <label htmlFor={`upload-${orderId}`} className="button button--icon">
              <Upload aria-hidden="true" size={16} />
              Add files
            </label>
          </>
        )}
      </div>
      <p className="muted">
        PDF, pictures, Word, Excel, PowerPoint, RTF or text, up to {MAX_FILE_BYTES / (1024 * 1024)} MB each. PDFs
        are copied into a verified print file; pictures and text files are turned into PDFs automatically; Office files
        must be prepared by staff.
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
                    {document.removed && (
                      <p className="muted">
                        Removed by {document.removed_by?.full_name ?? "—"} ({formatDateTime(document.removed_at)}):{" "}
                        {document.removal_reason}
                      </p>
                    )}
                  </td>
                  <td>
                    <span className={document.preparation_error ? "badge badge--error" : STATUS_BADGES[document.status] ?? "badge"}>
                      {document.preparation_error ? "Preparation failed" : isPreparing(document) ? "Preparing…" : document.status_label}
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
          orderNumber={orderNumber}
          explain={explain}
          onClose={() => {
            setPrinting(null);
            void load();
          }}
        />
      )}
    </section>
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
