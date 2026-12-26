import { Check, Download, Eye, Printer } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { ApiError } from "../../../api/client";
import {
  describeSettings,
  downloadOriginal,
  downloadPrintFile,
  getPreview,
  getPriceCheck,
  hasPrintFile,
  isConvertingOffice,
  isPreparing,
  listDocuments,
  needsOfficePreparation,
  officeProgram,
  retryPreparation,
  updatePriceAfterEdit,
  replaceWithEditedCopy,
  type DocumentRecord,
  type PriceCheck,
} from "../../../api/documents";
import {
  acceptOrder,
  rejectPortalOrder,
  changeOrderStatus,
  getOrder,
  LIMITS,
  PAYMENT_CHOICE_LABELS,
  type Order,
} from "../../../api/orders";
import { recordPayment, type PaymentHistory, type PaymentMethod } from "../../../api/payments";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { dataUrl, saveFile } from "../../../utils/files";
import { copiesLabel, formatDateTime, plural } from "../../../utils/format";
import { colourSummary } from "../../../utils/colourPages";
import { formatPesewas } from "../../../utils/money";
import { DocumentPreview } from "../documents/DocumentPreview";
import { OfficePreparation } from "../documents/DocumentsPanel";
import { attachEditedPdf, openInOffice, type OfficeResult } from "../documents/officeFiles";
import { CustomerNotice } from "./OrderCheckout";
import { CashShiftPanel } from "../payments/CashShiftPanel";

/**
 * R1: the order, one step at a time.
 *
 *   Accept -> Files -> Print -> Cost -> Payment
 *
 * Opening an order shows only the step it is at and that step's buttons;
 * everything else (editing lines, customer, notes, history, the full
 * documents and payments panels) is under "More details" on the order
 * screen. The step comes from the stage the backend works out from the
 * order's records (G4); this screen never decides it. "Cost" is the
 * printed order's price, looked at before the payment; accepting the
 * payment completes the order.
 */

type Apply = (change: (version: number) => Promise<Order>, message: string | ((order: Order) => string)) => Promise<ErrorView | null>;

export type StepKey = "accept" | "files" | "print" | "cost" | "payment";
type StepState = "done" | "current" | "waiting" | "skipped";

const STEPS: { key: StepKey; label: string }[] = [
  { key: "accept", label: "Accept" },
  { key: "files", label: "Files" },
  { key: "print", label: "Print" },
  { key: "cost", label: "Cost" },
  { key: "payment", label: "Payment" },
];

export function customerName(order: Order): string {
  return order.customer?.full_name ?? order.portal?.customer_name ?? order.walk_in_name ?? "Walk-in customer";
}

/** The step the order is at; "done" once it is complete (ready or collected). */
export function currentStep(order: Order, costReviewed: boolean): StepKey | "done" | "cancelled" {
  switch (order.progress.stage) {
    case "accept":
      return "accept";
    case "review":
      return "files";
    case "print":
      return "print";
    case "checkout":
      return costReviewed ? "payment" : "cost";
    case "complete":
      return "payment";
    case "cancelled":
      return "cancelled";
    default:
      return "done";
  }
}

function stepStates(order: Order, costReviewed: boolean): { key: StepKey; label: string; state: StepState; note?: string }[] {
  const now = currentStep(order, costReviewed);
  const at = now === "done" ? STEPS.length : now === "cancelled" ? -1 : STEPS.findIndex((step) => step.key === now);
  const { progress } = order;
  return STEPS.map((step, index) => {
    let state: StepState = index < at ? "done" : index === at ? "current" : "waiting";
    let note: string | undefined;
    if (step.key === "accept" && !progress.needs_acceptance) {
      state = "skipped";
      note = "Desk order";
    }
    if (step.key === "files" || step.key === "print") {
      if (progress.files_required === 0) note = "No files";
      else if (step.key === "print") note = `${progress.files_printed} of ${progress.files_required}`;
      else note = plural(progress.files_required, "file");
    }
    if (step.key === "cost" && order.pricing?.total_pesewas != null && state !== "waiting") note = formatPesewas(order.pricing.total_pesewas);
    if (step.key === "payment" && progress.fully_paid) {
      // A2: paid money is confirmed only by the admin's check.
      note =
        progress.money_state === "awaiting_check"
          ? "Paid – awaiting admin check"
          : progress.money_state === "not_found"
            ? "Paid – not found by admin"
            : "Paid";
    }
    return { ...step, state, note };
  });
}

const STATE_TEXT: Record<StepState, string> = { done: "done", current: "current step", waiting: "not yet", skipped: "not needed" };

/** Order code, customer and the five steps, kept at the top of the order. */
export function OrderStepHeader({ order, costReviewed }: { order: Order; costReviewed: boolean }) {
  const steps = stepStates(order, costReviewed);
  const finished = order.progress.stage === "ready" || order.progress.stage === "collected";
  return (
    <header className="stage-header" aria-label="Order progress">
      <div className="stage-header__who">
        <span className="stage-header__number">{order.order_number}</span>
        <span className="stage-header__customer">{customerName(order)}</span>
        {order.progress.stage === "cancelled" && <span className="badge badge--error">Cancelled</span>}
        {finished && <span className="badge badge--ok">{order.status_label}</span>}
      </div>
      <ol className="stage-bar">
        {steps.map((step, index) => (
          <li
            key={step.key}
            className={`stage-bar__step stage-bar__step--${step.state}`}
            aria-current={step.state === "current" ? "step" : undefined}
          >
            <span className="stage-bar__button">
              <span className="stage-bar__number" aria-hidden="true">
                {step.state === "done" ? "✓" : index + 1}
              </span>
              <span className="stage-bar__label">{step.label}</span>
              {step.note && <span className="stage-bar__note">{step.note}</span>}
              <span className="visually-hidden">, {STATE_TEXT[step.state]}</span>
            </span>
          </li>
        ))}
      </ol>
    </header>
  );
}

interface StepPanelProps {
  order: Order;
  apply: Apply;
  costReviewed: boolean;
  onCostReviewed: () => void;
  /** documents.view; manage = prepare Office files, print = printing.run. */
  documents?: { canManage: boolean; canPrint: boolean };
  /** payments.record: this person accepts the payment. */
  canTakePayment: boolean;
  /** customers.view: this person sees phone numbers. */
  canSeePhone: boolean;
  explain: (error: unknown) => ErrorView;
  /** A payment was recorded (history) or the balance changed elsewhere (null). */
  onPaid: (history: PaymentHistory | null) => void;
  /** Show a message at the top of the order. */
  onMessage: (message: string) => void;
  onPrintFile: (file: { id: string; name: string }) => void;
  /** Open "More details" at the lines (to price them) or the payments panel. */
  onOpenDetails: (target: "lines" | "payments") => void;
  /** Files changed here (an Office file prepared): load the order again. */
  onFilesChanged: () => void;
  filesRefresh: number;
}

/** The step the order is at: only what it needs, and its buttons. */
export function OrderStepPanel(props: StepPanelProps) {
  const { order, apply, costReviewed, documents, explain } = props;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const { progress } = order;
  const allowedTo = (status: string) => order.allowed.statuses.some((option) => option.status === status && !option.reason_required);

  async function run(change: (version: number) => Promise<Order>, text: string) {
    setBusy(true);
    setError(null);
    const problem = await apply(change, text);
    setBusy(false);
    if (problem) setError(problem);
  }

  function moveTo(status: "in_progress" | "ready_for_pickup" | "collected", text: string) {
    void run((version) => changeOrderStatus(order.id, { to_status: status, version, reason: null }), text);
  }

  const files = (mode: "review" | "print") =>
    documents ? (
      <OrderFiles
        orderId={order.id}
        mode={mode}
        canManage={documents.canManage}
        canPrint={documents.canPrint}
        canPrice={order.pricing !== undefined}
        orderOpen={order.status === "received" || order.status === "in_progress" || order.status === "ready_for_pickup"}
        orderVersion={order.version}
        nextFileId={progress.next_file?.id ?? null}
        explain={explain}
        onPrint={props.onPrintFile}
        onChanged={props.onFilesChanged}
        refreshKey={props.filesRefresh}
      />
    ) : null;

  let title: string;
  let body: ReactNode = null;
  let content: ReactNode = null;
  let action: ReactNode = null;

  switch (currentStep(order, costReviewed)) {
    case "accept":
      title = "New order: accept it?";
      content = <AcceptSummary order={order} />;
      action = order.allowed.accept ? (
        <>
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => void run((version) => acceptOrder(order.id, { version }), "Order accepted. Next: check the customer's files.")}
          >
            {busy ? "Accepting…" : "Accept order"}
          </button>
          {order.allowed.reject && <RejectOrder order={order} apply={apply} disabled={busy} />}
        </>
      ) : (
        <p className="muted">Waiting for a staff member to accept this order.</p>
      );
      break;
    case "files":
      title = "The customer's files";
      body =
        progress.files_required === 0
          ? "This order has no files to print."
          : "Check each file and how the customer wants it printed, then go to printing.";
      content = files("review");
      action = allowedTo("in_progress") ? (
        <button type="button" className="button" disabled={busy} onClick={() => moveTo("in_progress", "Work started. Next: print the files.")}>
          {busy ? "Saving…" : progress.files_required === 0 ? "Start work" : "Go to printing"}
        </button>
      ) : (
        <p className="muted">You cannot start work on this order.</p>
      );
      break;
    case "print":
      title = "Print";
      body = `${progress.files_printed} of ${progress.files_required} files printed. A file counts once you confirm it came out right.`;
      content = files("print");
      if (!documents?.canPrint) action = <p className="muted">You cannot print files.</p>;
      break;
    case "cost":
      title = "Cost";
      content = <CostSummary order={order} />;
      if (!order.pricing) {
        action = <p className="muted">The cashier checks the cost and takes the payment.</p>;
      } else if (!order.pricing.is_priced) {
        action = (
          <button type="button" className="button" onClick={() => props.onOpenDetails("lines")}>
            Price the lines
          </button>
        );
      } else {
        action = (
          <button type="button" className="button" onClick={props.onCostReviewed}>
            Continue to payment
          </button>
        );
      }
      break;
    case "payment":
      title = "Payment";
      if (progress.fully_paid) {
        body =
          progress.money_state === "awaiting_check"
            ? "The order is fully paid. The money is awaiting the admin's check; the customer can still collect."
            : progress.money_state === "not_found"
              ? "The order is marked paid, but the admin did not find part of the payment. See the admin's note."
              : "The order is fully paid.";
        action = allowedTo("ready_for_pickup") ? (
          <button type="button" className="button" disabled={busy} onClick={() => moveTo("ready_for_pickup", "Order complete: ready for pickup.")}>
            {busy ? "Saving…" : "Complete order"}
          </button>
        ) : (
          <p className="muted">You cannot complete this order.</p>
        );
      } else if (props.canTakePayment) {
        content = (
          <AcceptPayment
            order={order}
            explain={explain}
            onPaid={props.onPaid}
            onMessage={props.onMessage}
            onOtherAmount={() => props.onOpenDetails("payments")}
          />
        );
      } else {
        body = "Everything is printed. The customer still has to pay.";
        action = <p className="muted">Waiting for the cashier to accept the payment.</p>;
      }
      break;
    case "cancelled":
      title = "Cancelled";
      body = order.cancel_reason ? `This order was cancelled. Reason: ${order.cancel_reason}` : "This order was cancelled.";
      break;
    case "done":
    default:
      if (order.progress.stage === "collected") {
        title = "Collected";
        body = order.collected_at ? `Collected on ${formatDateTime(order.collected_at)}. This order is finished.` : "This order is finished.";
        content = <CustomerNotice order={order} canSeePhone={props.canSeePhone} apply={apply} />;
      } else {
        title = "Ready for pickup";
        body = progress.ready_at ? `Printed and paid. Ready since ${formatDateTime(progress.ready_at)}.` : "Waiting for the customer to collect it.";
        content = <CustomerNotice order={order} canSeePhone={props.canSeePhone} apply={apply} />;
        action = allowedTo("collected") ? (
          <button type="button" className="button" disabled={busy} onClick={() => moveTo("collected", "The order was collected.")}>
            {busy ? "Saving…" : "Mark collected"}
          </button>
        ) : (
          <p className="muted">The front desk hands the order over.</p>
        );
      }
      break;
  }

  return (
    <section className="panel stage-panel step-panel" aria-live="polite">
      <h2>{title}</h2>
      {body && <p>{body}</p>}
      {content}
      {action && <div className="button-row">{action}</div>}
      <FormError error={error} />
    </section>
  );
}

// --- Accept --------------------------------------------------------------------------------

function AcceptSummary({ order }: { order: Order }) {
  const portal = order.portal;
  const { progress } = order;
  return (
    <dl className="facts step-facts">
      <div>
        <dt>From</dt>
        <dd>
          <strong>{portal?.customer_name ?? customerName(order)}</strong>
          {portal?.phone && <span> · {portal.phone}</span>}
        </dd>
      </div>
      {portal && (
        <div>
          <dt>Request</dt>
          <dd>
            {portal.reference}
            {portal.submitted_at && <span className="muted"> · sent {formatDateTime(portal.submitted_at)}</span>}
          </dd>
        </div>
      )}
      <div>
        <dt>Files</dt>
        <dd>{progress.files_required === 0 ? "No files" : plural(progress.files_required, "file")}</dd>
      </div>
      <div>
        <dt>Will pay by</dt>
        <dd>{order.payment_choice ? PAYMENT_CHOICE_LABELS[order.payment_choice] : <span className="muted">Not chosen yet</span>}</dd>
      </div>
      {order.customer_notes && (
        <div className="facts__wide">
          <dt>Customer's message</dt>
          <dd className="preserve-lines facts__note">{order.customer_notes}</dd>
        </div>
      )}
    </dl>
  );
}

/** "Reject": cancels the order with a reason the customer's tracking page shows as cancelled. */
function RejectOrder({ order, apply, disabled }: { order: Order; apply: Apply; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  if (!open) {
    return (
      <button type="button" className="button button--secondary" disabled={disabled} onClick={() => setOpen(true)}>
        Reject
      </button>
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const problem = await apply((version) => rejectPortalOrder(order.id, { version, reason }), "The order was rejected.");
    setBusy(false);
    if (problem) setError(problem);
  }

  return (
    <form className="step-reject" onSubmit={submit} noValidate>
      <div className="field">
        <label htmlFor="reject-reason">Why are you rejecting it?</label>
        <input
          id="reject-reason"
          value={reason}
          maxLength={LIMITS.reasonMax}
          onChange={(event) => setReason(event.target.value)}
          required
        />
      </div>
      <div className="button-row">
        <button type="submit" className="button button--danger" disabled={busy}>
          {busy ? "Rejecting…" : "Reject order"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={() => setOpen(false)}>
          Keep it
        </button>
      </div>
      <FormError error={error} />
    </form>
  );
}

// --- D1: the first page as a small picture --------------------------------------------------

/** The file's first page (its first preview), or nothing while there is none. */
function FileThumb({ file }: { file: DocumentRecord }) {
  const [image, setImage] = useState<string | null>(null);
  useEffect(() => {
    if (file.preview_pages < 1) return undefined;
    let current = true;
    getPreview(file.id, 1)
      .then(dataUrl)
      .then(
        (url) => current && setImage(url),
        () => undefined,
      );
    return () => {
      current = false;
    };
  }, [file.id, file.preview_pages]);
  if (!image) return null;
  return <img className="file-thumb" src={image} alt="" />;
}

// --- P7: the price after an edit -------------------------------------------------------------

/** When an edited file's pages no longer match its price: old and new price, one click to update. */
function PriceAfterEdit({
  file,
  orderVersion,
  explain,
  onUpdated,
}: {
  file: DocumentRecord;
  orderVersion: number;
  explain: (error: unknown) => ErrorView;
  onUpdated: () => void;
}) {
  const [check, setCheck] = useState<PriceCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let active = true;
    getPriceCheck(file.id)
      .then((result) => active && setCheck(result))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [file.id, file.page_count, orderVersion]);

  if (!check?.needed) return null;

  async function update() {
    setBusy(true);
    setError(null);
    try {
      await updatePriceAfterEdit(file.id, orderVersion);
      onUpdated();
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  const before = check.subtotal_before_pesewas;
  const after = check.subtotal_after_pesewas;
  return (
    <div className="price-after-edit" role="status">
      <p>
        <strong>
          Now {plural(check.pages_after ?? 0, "page")} (was {check.pages_before}).
        </strong>{" "}
        {after !== null && before !== null
          ? `Price ${formatPesewas(before)} → ${formatPesewas(after)}.`
          : check.problem ?? "Price this line by hand."}
      </p>
      {check.locked ? (
        <p className="muted">This order already has a payment, so its prices cannot change.</p>
      ) : (
        after !== null && (
          <button type="button" className="button button--small" disabled={busy} onClick={() => void update()}>
            {busy ? "Updating…" : "Update price"}
          </button>
        )
      )}
      <FormError error={error} />
    </div>
  );
}

// --- Files and Print -------------------------------------------------------------------------

const POLL_MS = 3000;

interface OrderFilesProps {
  orderId: string;
  mode: "review" | "print";
  canManage: boolean;
  canPrint: boolean;
  /** P7: this employee sees prices (and may update them after an edit). */
  canPrice: boolean;
  orderOpen: boolean;
  orderVersion: number;
  nextFileId: string | null;
  explain: (error: unknown) => ErrorView;
  onPrint: (file: { id: string; name: string }) => void;
  onChanged: () => void;
  refreshKey: number;
}

/** The order's files as cards: what each is, how the customer wants it, and its one action. */
function OrderFiles({ orderId, mode, canManage, canPrint, canPrice, orderOpen, orderVersion, nextFileId, explain, onPrint, onChanged, refreshKey }: OrderFilesProps) {
  const [files, setFiles] = useState<DocumentRecord[] | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState<DocumentRecord | null>(null);

  const load = useCallback(async () => {
    try {
      setFiles(await listDocuments(orderId));
    } catch (caught) {
      setError(explain(caught));
    }
  }, [orderId, explain, refreshKey]); // refreshKey: a file was printed elsewhere

  useEffect(() => {
    void load();
  }, [load]);

  // While a file is being prepared, look again every few seconds.
  const preparing = files?.some(isPreparing) ?? false;
  const wasPreparing = useRef(false);
  useEffect(() => {
    if (wasPreparing.current && !preparing) onChanged();
    wasPreparing.current = preparing;
  }, [preparing, onChanged]);
  useEffect(() => {
    if (!preparing) return undefined;
    const timer = window.setTimeout(() => void load(), POLL_MS);
    return () => window.clearTimeout(timer);
  }, [preparing, files, load]);

  async function office(file: DocumentRecord, action: () => Promise<OfficeResult>) {
    setBusyId(file.id);
    setError(null);
    setMessage(null);
    try {
      const result = await action();
      if (result.ok) setMessage(result.message);
      else setError({ message: result.message, items: [] });
      await load();
      onChanged();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
  }

  /** P6: save the customer's original (or the PDF made from it) to the PC's Downloads folder. */
  async function download(file: DocumentRecord, pdf: boolean) {
    setBusyId(file.id);
    setError(null);
    try {
      const blob = pdf ? await downloadPrintFile(file.id) : await downloadOriginal(file.id);
      const name = pdf ? `${file.name.replace(/\.[^.]+$/, "")}.pdf` : file.name;
      saveFile(blob, name);
      setMessage(`${name} was saved to this PC's Downloads folder.`);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
  }

  if (files === null) return error ? <FormError error={error} /> : <p className="muted">Loading files…</p>;
  if (files.length === 0) return <p className="muted">No files on this order.</p>;

  return (
    <>
      {message && <Notice>{message}</Notice>}
      <FormError error={error} />
      <ul className="step-files">
        {files.map((file) => {
          const settings = file.print_settings?.settings ?? null;
          const isNext = file.id === nextFileId;
          const printable = canPrint && hasPrintFile(file);
          return (
            <li key={file.id} className={isNext && mode === "print" ? "step-file step-file--next" : "step-file"}>
              <div className="step-file__head">
                <FileThumb file={file} />
                <strong className="document-name">{file.name}</strong>
                <FileState file={file} />
              </div>
              <p className="step-file__meta muted">
                {file.type_label}
                {file.page_count ? ` · ${plural(file.page_count, "page")}` : ""}
              </p>
              {settings ? (
                <p className="step-file__choices">
                  {describeSettings(settings)}
                  {settings.extras.length > 0 && ` · then ${settings.extras.join(", ")}`}
                </p>
              ) : (
                <p className="step-file__choices muted">How to print it is not known yet; choose when printing.</p>
              )}
              {mode === "review" && canManage && needsOfficePreparation(file) && (
                <OfficePreparation
                  document={file}
                  busy={busyId === file.id}
                  onOpen={() => void office(file, () => openInOffice(file))}
                  onAttach={(chosen) => void office(file, () => attachEditedPdf(file, chosen))}
                  onRetry={() =>
                    void office(file, async () => {
                      await retryPreparation(file.id);
                      return { ok: true, message: `${file.name}: PrintFlow will try converting it again.` };
                    })
                  }
                />
              )}
              {canPrice && officeProgram(file) && !file.removed && hasPrintFile(file) && (
                <PriceAfterEdit file={file} orderVersion={orderVersion} explain={explain} onUpdated={() => void load().then(onChanged)} />
              )}
              <div className="button-row button-row--tight">
                {file.preview_pages > 0 && (
                  <button type="button" className="button button--secondary button--small button--icon" onClick={() => setPreviewing(file)}>
                    <Eye aria-hidden="true" size={14} />
                    Preview
                  </button>
                )}
                {/* P7: edit a converted Word, Excel or PowerPoint file in Office, then use the edit. */}
                {canManage && orderOpen && officeProgram(file) && !file.removed && hasPrintFile(file) && (
                  <>
                    <button
                      type="button"
                      className="button button--secondary button--small"
                      disabled={busyId === file.id}
                      onClick={() =>
                        void office(file, async () => {
                          const opened = await openInOffice(file);
                          return opened.ok
                            ? { ok: true, message: `${file.name} is open in ${officeProgram(file)}. Make your changes, save, close it, then press Done editing.` }
                            : opened;
                        })
                      }
                    >
                      Edit in {officeProgram(file)}
                    </button>
                    <button
                      type="button"
                      className="button button--secondary button--small"
                      disabled={busyId === file.id}
                      onClick={() =>
                        void office(file, async () => {
                          const edited = await replaceWithEditedCopy(file.id);
                          return {
                            ok: true,
                            message: `${edited.name} replaces ${file.name} (kept as removed). Word is counting its pages; if the price changes you can update it here.`,
                          };
                        })
                      }
                    >
                      Done editing
                    </button>
                  </>
                )}
                {/* P6: the customer's file exactly as sent, and the PDF made from it. */}
                <button
                  type="button"
                  className="button button--secondary button--small button--icon"
                  disabled={busyId === file.id}
                  onClick={() => void download(file, false)}
                >
                  <Download aria-hidden="true" size={14} />
                  Download
                </button>
                {hasPrintFile(file) && file.type_label !== "PDF" && (
                  <button
                    type="button"
                    className="button button--secondary button--small button--icon"
                    disabled={busyId === file.id}
                    onClick={() => void download(file, true)}
                  >
                    <Download aria-hidden="true" size={14} />
                    Download PDF
                  </button>
                )}
                {mode === "print" && printable && (
                  <button
                    type="button"
                    className={isNext ? "button button--small button--icon" : "button button--secondary button--small button--icon"}
                    onClick={() => onPrint({ id: file.id, name: file.name })}
                  >
                    <Printer aria-hidden="true" size={14} />
                    {isNext ? "Print this file next" : "Print"}
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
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
    </>
  );
}

function FileState({ file }: { file: DocumentRecord }) {
  if (file.preparation_error) return <span className="badge badge--error">Preparation failed</span>;
  if (isConvertingOffice(file)) return <span className="badge badge--info">Converting with {officeProgram(file)}…</span>;
  if (isPreparing(file)) return <span className="badge badge--info">Preparing…</span>;
  if (hasPrintFile(file))
    return (
      <span className="badge badge--ok">
        <Check aria-hidden="true" size={12} /> Ready to print
      </span>
    );
  return <span className="badge">{file.status_label}</span>;
}

// --- Cost --------------------------------------------------------------------------------------

function lineDetail(line: Order["lines"][number]): string {
  const parts: string[] = [];
  const pages = line.price?.inputs.pages;
  if (pages) parts.push(plural(pages, "page"));
  parts.push(copiesLabel(line.copies));
  const colour = colourSummary(line);
  if (colour) parts.push(colour);
  if (line.price?.inputs.sides) parts.push(line.price.inputs.sides === "double" ? "double-sided" : "single-sided");
  if (line.orientation) parts.push(line.orientation);
  return parts.join(" · ");
}

/** What the printed order costs, line by line, from the price list. */
function CostSummary({ order }: { order: Order }) {
  const pricing = order.pricing;
  const lines = order.lines.filter((line) => line.removed_at === null);
  if (!pricing) return <p className="muted">Everything is printed.</p>;
  return (
    <div className="cost-summary">
      <table className="table table--compact">
        <thead>
          <tr>
            <th scope="col">Work</th>
            <th scope="col" className="cost-summary__amount">
              Amount
            </th>
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => (
            <tr key={line.id}>
              <td>
                <strong>{line.description}</strong>
                <br />
                <span className="muted">{lineDetail(line)}</span>
              </td>
              <td className="cost-summary__amount">
                {line.price ? formatPesewas(line.price.subtotal_pesewas) : <span className="badge badge--warn">Not priced</span>}
              </td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          {pricing.adjustments_pesewas ? (
            <tr>
              <td>Discounts and charges</td>
              <td className="cost-summary__amount">{formatPesewas(pricing.adjustments_pesewas)}</td>
            </tr>
          ) : null}
          {pricing.tax_pesewas ? (
            <tr>
              <td>Taxes</td>
              <td className="cost-summary__amount">{formatPesewas(pricing.tax_pesewas)}</td>
            </tr>
          ) : null}
          <tr className="cost-summary__total">
            <td>Total</td>
            <td className="cost-summary__amount">
              {pricing.total_pesewas !== null ? formatPesewas(pricing.total_pesewas) : "Not priced yet"}
            </td>
          </tr>
        </tfoot>
      </table>
      {!pricing.is_priced && (
        <p className="muted">
          {plural(pricing.unpriced_lines, "line")} still {pricing.unpriced_lines === 1 ? "needs" : "need"} a price before the customer can pay.
        </p>
      )}
    </div>
  );
}

// --- Payment -------------------------------------------------------------------------------------

interface AcceptPaymentProps {
  order: Order;
  explain: (error: unknown) => ErrorView;
  onPaid: (history: PaymentHistory | null) => void;
  onMessage: (message: string) => void;
  onOtherAmount: () => void;
}

/**
 * The customer's payment: MoMo (they send it to the shop's number with
 * their request reference; staff check the shop's MoMo phone) or cash.
 * "Accept payment" records exactly the balance shown and then completes the
 * order. The backend refuses it if the balance changed meanwhile, and a
 * double click reuses the same request key, so only one payment is made.
 */
function AcceptPayment({ order, explain, onPaid, onMessage, onOtherAmount }: AcceptPaymentProps) {
  const { progress } = order;
  const balance = progress.balance_pesewas ?? null;
  const amount = progress.balance ?? null;
  const [method, setMethod] = useState<PaymentMethod>(order.payment_choice === "mobile_money" ? "mobile_money" : "cash");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  // T4: the MoMo transaction ID; cash needs an open cash shift.
  const [transactionId, setTransactionId] = useState("");
  const [needsShift, setNeedsShift] = useState(false);
  const requestKey = useRef<string | null>(null);
  // A double click reaches this twice before the button disables: run once.
  const running = useRef(false);

  if (balance === null || amount === null) return <p className="muted">The balance is not known yet.</p>;

  async function accept() {
    if (running.current || balance === null || amount === null) return;
    running.current = true;
    setBusy(true);
    setError(null);
    requestKey.current ??= crypto.randomUUID();
    let history: PaymentHistory;
    try {
      history = await recordPayment(order.id, method, amount, requestKey.current, {
        expectedBalancePesewas: balance,
        transactionId: method === "mobile_money" ? transactionId : undefined,
      });
    } catch (caught) {
      setNeedsShift(caught instanceof ApiError && caught.code === "shift_required");
      setError(explain(caught));
      if (caught instanceof ApiError && caught.code === "balance_changed") {
        requestKey.current = null;
        onPaid(null);
      }
      running.current = false;
      setBusy(false);
      return;
    }
    // Paid: complete the order (ready for pickup) when the rules allow it now.
    let text = `Payment of ${formatPesewas(balance)} accepted.`;
    try {
      const fresh = await getOrder(order.id);
      const canComplete = fresh.progress.stage === "complete" &&
        fresh.allowed.statuses.some((option) => option.status === "ready_for_pickup" && !option.reason_required);
      if (canComplete) {
        await changeOrderStatus(order.id, { to_status: "ready_for_pickup", version: fresh.version, reason: null });
        text += " The order is complete and ready for pickup.";
      }
    } catch {
      text += " Press Complete order to finish.";
    }
    onMessage(text);
    onPaid(history);
    running.current = false;
    setBusy(false);
  }

  const momo = method === "mobile_money";
  const reference = order.portal?.reference;
  return (
    <div className="step-payment">
      <p className="step-payment__amount">
        To pay: <strong>{formatPesewas(balance)}</strong>
        {progress.paid_pesewas ? <span className="muted"> (already paid {formatPesewas(progress.paid_pesewas)})</span> : null}
      </p>
      <p>
        {momo
          ? `Mobile Money: check the shop's MoMo phone for ${formatPesewas(balance)} from ${customerName(order)}${
              reference ? ` with the reference ${reference}` : ""
            }. When it has arrived, accept the payment.`
          : `Cash: take ${formatPesewas(balance)} from the customer, then accept the payment.`}
      </p>
      {momo && (
        <div className="field field--short">
          <label htmlFor="step_transaction_id">MoMo transaction ID</label>
          <input
            id="step_transaction_id"
            value={transactionId}
            disabled={busy}
            onChange={(event) => {
              requestKey.current = null;
              setTransactionId(event.target.value);
            }}
            maxLength={60}
            autoComplete="off"
            spellCheck={false}
            placeholder="From the MoMo message"
          />
          <p className="field__hint">Each transaction ID can be used once.</p>
        </div>
      )}
      <div className="button-row">
        <button type="button" className="button" disabled={busy || (momo && !transactionId.trim())} onClick={() => void accept()}>
          {busy ? "Saving…" : momo ? "Accept MoMo payment" : "Accept cash payment"}
        </button>
      </div>
      <p className="step-payment__other">
        <button
          type="button"
          className="inline-link"
          disabled={busy}
          onClick={() => {
            requestKey.current = null;
            setMethod(momo ? "cash" : "mobile_money");
          }}
        >
          {momo ? "Paid in cash instead" : "Paid by MoMo instead"}
        </button>
        {" · "}
        <button type="button" className="inline-link" disabled={busy} onClick={onOtherAmount}>
          Different amount or part payment
        </button>
      </p>
      <FormError error={error} />
      {needsShift && (
        <CashShiftPanel
          compact
          explain={explain}
          onChanged={(shift) => {
            if (shift) {
              setNeedsShift(false);
              setError(null);
            }
          }}
        />
      )}
    </div>
  );
}
