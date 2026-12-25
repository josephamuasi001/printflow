import { ArrowLeft, ChevronDown, ChevronUp, Plus } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError } from "../../../api/client";
import { getOrderPayments, type PaymentHistory } from "../../../api/payments";
import {
  addOrderLine,
  cancelOrder,
  deleteOrder,
  changeOrderStatus,
  getOrder,
  LIMITS,
  OPEN_STATUSES,
  PAYMENT_CHOICE_LABELS,
  priceLineFromFiles,
  removeOrderLine,
  updateOrder,
  updateOrderLine,
  type Order,
  type OrderChanges,
  type OrderLine,
  type OrderStatus,
  type StatusOption,
} from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { copiesLabel, formatDate, formatDateTime, plural, todayIso } from "../../../utils/format";
import { colourSummary } from "../../../utils/colourPages";
import { formatPesewas } from "../../../utils/money";
import { CustomerPicker, type CustomerChoice } from "./CustomerPicker";
import { emptyPricing, pricingFromLine, toPricingInput } from "./LinePricingFields";
import { emptyLine, LineFields, toFileLineInput, toLineInput, type DraftLine, type PricingContext } from "./OrderLinesEditor";
import { DocumentsPanel } from "../documents/DocumentsPanel";
import { PrintDocumentDialog } from "../documents/PrintDocumentDialog";
import { OrderStepHeader, OrderStepPanel } from "./OrderStages";
import { OrderHistory } from "./OrderHistory";
import { OrderPricePanel } from "./OrderPricePanel";
import { OrderPriceSummary } from "./OrderPriceSummary";
import { OrderBadges } from "./OrderStatusBadge";
import { useAutoPricing } from "./useAutoPricing";
import { OrderPaymentsPanel } from "../payments/OrderPaymentsPanel";

interface Props {
  orderId: string;
  /** Message to show on arrival, e.g. "Order PF-… created." */
  message?: string | null;
  canAddCustomers: boolean;
  explain: (error: unknown) => ErrorView;
  /** Open a customer's page (only offered to employees who can view customers). */
  onOpenCustomer?: (customerId: string) => void;
  /** The order changed: lists should reload when shown again. */
  onChanged: () => void;
  onBack: () => void;
  /** Present when this employee may price lines (pricing.view). */
  pricing?: PricingContext;
  /** Phase 7/8: documents.view plus separate manage and print capabilities. */
  /** canAttach (T3): documents.attach; without canManage only for desk orders `me` made. */
  documents?: { canManage: boolean; canPrint: boolean; canAttach?: boolean; me?: string };
  /** Phase 9: payment ledger and receipt permissions. */
  payments?: { canIssueReceipt: boolean };
}

/**
 * Runs one change with the version this screen loaded. Returns null when it
 * worked, or the error to show next to the form that asked.
 */
type Apply = (change: (version: number) => Promise<Order>, message: string | ((order: Order) => string)) => Promise<ErrorView | null>;

const CHANGED_ELSEWHERE =
  "Someone else changed this order a moment ago. The latest version is shown now; check it and try again.";

/**
 * One order (R1): the step it is at, one at a time (Accept, Files, Print,
 * Cost, Payment), with only that step's buttons. Everything else (lines,
 * prices, payments, customer, notes, documents, history) is under
 * "More details", closed by default.
 */
export function OrderDetail({ orderId, message: initialMessage = null, canAddCustomers, explain, onOpenCustomer, onChanged, onBack, pricing, documents, payments }: Props) {
  const [order, setOrder] = useState<Order | null>(null);
  const [paymentHistory, setPaymentHistory] = useState<PaymentHistory | null>(null);
  const [paymentLoadError, setPaymentLoadError] = useState<ErrorView | null>(null);
  const [showSummary, setShowSummary] = useState(false);
  const [message, setMessage] = useState<string | null>(initialMessage);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  // Shown at the top: the forms below are rebuilt when the latest version loads.
  const [conflict, setConflict] = useState<ErrorView | null>(null);
  // R1: the file being printed from the Print step, a counter that makes
  // the file lists load again after that, whether staff looked at the cost
  // (then the Payment step shows) and the "More details" section.
  const [costReviewed, setCostReviewed] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [scrollTo, setScrollTo] = useState<string | null>(null);
  const [printingFile, setPrintingFile] = useState<{ id: string; name: string } | null>(null);
  const [documentsRefresh, setDocumentsRefresh] = useState(0);

  const load = useCallback(async () => {
    try {
      const currentOrder = await getOrder(orderId);
      setOrder(currentOrder);
      setLoadError(null);
      if (payments) {
        setPaymentHistory(null);
        setPaymentLoadError(null);
        try {
          setPaymentHistory(await getOrderPayments(orderId));
        } catch (caught) {
          setPaymentLoadError(explain(caught));
        }
      }
    } catch (error) {
      setOrder(null);
      setLoadError(notFoundOr(error, explain));
    }
  }, [orderId, explain, payments]);

  useEffect(() => {
    void load();
  }, [load]);

  // "Price the lines" / "Different amount": open More details, then go there.
  useEffect(() => {
    if (!showDetails || !scrollTo) return;
    document.getElementById(scrollTo)?.scrollIntoView({ behavior: "smooth", block: "start" });
    setScrollTo(null);
  }, [showDetails, scrollTo]);

  // Something outside the order's own forms changed it (a file printed,
  // uploaded or removed; a payment): load the order again for its stage.
  const refresh = useCallback(async () => {
    try {
      setOrder(await getOrder(orderId));
      onChanged();
    } catch (error) {
      setLoadError(notFoundOr(error, explain));
    }
  }, [orderId, explain, onChanged]);

  // R2: a converted Office file's line is priced from the customer's choices.
  const onAutoPriced = useCallback(
    (text: string) => {
      setMessage(text);
      void refresh();
    },
    [refresh],
  );
  useAutoPricing(order, Boolean(pricing && documents), onAutoPriced);

  const apply: Apply = useCallback(
    async (change, text) => {
      if (!order) return null;
      try {
        const updated = await change(order.version);
        setOrder(updated);
        setMessage(typeof text === "function" ? text(updated) : text);
        setConflict(null);
        onChanged();
        return null;
      } catch (error) {
        if (error instanceof ApiError && error.status === 409 && error.code === "order_changed") {
          setMessage(null);
          setConflict({ message: CHANGED_ELSEWHERE, items: [] });
          await load();
          return null;
        }
        if (error instanceof ApiError && error.status === 404) {
          setOrder(null);
          setLoadError(notFoundOr(error, explain));
          return null;
        }
        return explain(error);
      }
    },
    [order, load, explain, onChanged],
  );

  const back = (
    <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
      <ArrowLeft aria-hidden="true" size={16} />
      Back to orders
    </button>
  );

  if (!order) {
    return (
      <>
        {back}
        <FormError error={loadError} />
        {!loadError && (
          <p className="muted" role="status">
            Loading order…
          </p>
        )}
      </>
    );
  }

  if (showSummary) {
    return <OrderPriceSummary orderId={order.id} explain={explain} onBack={() => setShowSummary(false)} />;
  }

  const activeLines = order.lines.filter((line) => line.removed_at === null);
  // Moving forward is the step panel's main action; "More details" keeps the
  // explained moves back and cancelling.
  const showActions = order.allowed.statuses.some((option) => option.reason_required) || order.allowed.cancel;
  // The cost was looked at for this checkout only.
  const costLooked = costReviewed && order.progress.stage === "checkout";
  const financialLocked = payments !== undefined && (paymentHistory === null || paymentHistory.payments.length > 0);

  return (
    <>
      {back}

      <OrderStepHeader order={order} costReviewed={costLooked} />
      {order.deleted && (
        <p className="order-deleted" role="status">
          Deleted on {formatDateTime(order.deleted.deleted_at)}
          {order.deleted.deleted_by ? ` by ${order.deleted.deleted_by.full_name}` : ""}: {order.deleted.reason}. It is hidden from
          the orders list, the dashboard and the reports.
        </p>
      )}
      {message && <Notice>{message}</Notice>}
      <FormError error={conflict} />
      <OrderStepPanel
        key={`step-${order.version}-${order.progress.stage}`}
        order={order}
        apply={apply}
        costReviewed={costLooked}
        onCostReviewed={() => {
          setMessage(null);
          setCostReviewed(true);
        }}
        documents={documents}
        canTakePayment={payments !== undefined}
        // Only staff with customers.view get onOpenCustomer (and phone numbers).
        canSeePhone={onOpenCustomer !== undefined}
        explain={explain}
        onPaid={(history) => {
          if (history) {
            setPaymentHistory(history);
            setPaymentLoadError(null);
            void refresh();
          } else {
            // The balance changed elsewhere: load the order and its payments again.
            void load();
          }
        }}
        onMessage={setMessage}
        onPrintFile={setPrintingFile}
        onOpenDetails={(target) => {
          setShowDetails(true);
          setScrollTo(target === "lines" ? "order-lines" : "order-payments");
        }}
        onFilesChanged={() => void refresh()}
        filesRefresh={documentsRefresh}
      />
      {printingFile && (
        <PrintDocumentDialog
          key={printingFile.id}
          documentId={printingFile.id}
          name={printingFile.name}
          orderId={order.id}
          orderNumber={order.order_number}
          canLink={Boolean(documents?.canManage) && OPEN_STATUSES.includes(order.status)}
          explain={explain}
          onClose={() => {
            // The message of the step before printing no longer applies.
            setMessage(null);
            setPrintingFile(null);
            setDocumentsRefresh((count) => count + 1);
            void refresh();
          }}
        />
      )}

      <div className="more-details">
        <button
          type="button"
          className="button button--secondary button--icon more-details__toggle"
          aria-expanded={showDetails}
          aria-controls="order-more-details"
          onClick={() => setShowDetails((shown) => !shown)}
        >
          {showDetails ? <ChevronUp aria-hidden="true" size={16} /> : <ChevronDown aria-hidden="true" size={16} />}
          {showDetails ? "Hide details" : "More details"}
        </button>
        <span className="muted">Edit lines and prices, other payments, customer, notes, all files and history.</span>
      </div>

      {showDetails && (
        <div id="order-more-details">
          <section className="panel">
            <header className="panel__header panel__header--plain">
              <div>
                <h2>Order summary</h2>
                <p className="muted">
                  <span className="order-number">{order.order_number}</span> · submitted {formatDateTime(order.created_at)}
                </p>
              </div>
              <OrderBadges
                status={order.status}
                label={order.status_label}
                isUrgent={order.is_urgent}
                dueDate={order.due_date}
                source={order.source}
                online={order.online}
                awaitingAcceptance={awaitingAcceptance(order)}
              />
            </header>
            <dl className="facts">
              <div>
                <dt>Customer</dt>
                <dd>
                  <CustomerSummary order={order} onOpenCustomer={onOpenCustomer} />
                </dd>
              </div>
              <div>
                <dt>Collection date</dt>
                <dd>{order.due_date ? formatDate(order.due_date) : "Not set"}</dd>
              </div>
              <div>
                <dt>Work</dt>
                <dd>
                  {plural(activeLines.length, "line")},{" "}
                  {copiesLabel(activeLines.reduce((sum, line) => sum + line.copies, 0))}
                </dd>
              </div>
              {order.pricing && (
                <div>
                  <dt>Total</dt>
                  <dd>
                    {order.pricing.total_pesewas !== null ? (
                      <span className="facts__strong">{formatPesewas(order.pricing.total_pesewas)}</span>
                    ) : (
                      <span className="muted">Not priced yet</span>
                    )}
                  </dd>
                </div>
              )}
              <div>
                <dt>Received</dt>
                <dd>
                  {formatDateTime(order.created_at)}
                  {order.created_by ? ` by ${order.created_by.full_name}` : " from the customer's phone"}
                </dd>
              </div>
              <div>
                <dt>Status since</dt>
                <dd>{formatDateTime(order.status_changed_at)}</dd>
              </div>
              {order.collected_at && (
                <div>
                  <dt>Collected</dt>
                  <dd>{formatDateTime(order.collected_at)}</dd>
                </div>
              )}
              {order.cancelled_at && (
                <div className="facts__wide">
                  <dt>Cancelled</dt>
                  <dd>
                    {formatDateTime(order.cancelled_at)}. Reason: {order.cancel_reason}
                  </dd>
                </div>
              )}
              {order.customer_notes && (
                <div className="facts__wide">
                  <dt>Customer notes</dt>
                  <dd className="preserve-lines facts__note">{order.customer_notes}</dd>
                </div>
              )}
            </dl>
            {!order.allowed.edit && order.status !== "collected" && order.status !== "cancelled" && (
              <p className="muted">You can move this order through its stages; only the front desk can change its details.</p>
            )}
            {(order.status === "collected" || order.status === "cancelled") && (
              <p className="muted">This order is closed, so its details can no longer be changed.</p>
            )}
          </section>

          {order.portal && <PortalRequestPanel order={order} />}
          {showActions && <StatusPanel key={`status-${order.version}`} order={order} apply={apply} hasPayments={Boolean(paymentHistory && paymentHistory.payments.length > 0)} />}
          {order.allowed.delete && (
            <DeleteOrderPanel
              key={`delete-${order.version}`}
              order={order}
              explain={explain}
              onDeleted={() => {
                onChanged();
                onBack();
              }}
            />
          )}
          <div id="order-lines">
            <LinesPanel order={order} apply={apply} pricing={pricing} financialLocked={financialLocked} />
          </div>
          {order.pricing && <OrderPricePanel order={order} apply={apply} explain={explain} financialLocked={financialLocked} onShowSummary={() => setShowSummary(true)} />}
          {payments && (
            <div id="order-payments">
              <OrderPaymentsPanel
                history={paymentHistory}
                loadError={paymentLoadError}
                canIssueReceipt={payments.canIssueReceipt}
                onUpdated={(updated) => {
                  setPaymentHistory(updated);
                  setPaymentLoadError(null);
                  void refresh();
                }}
                onChanged={onChanged}
                explain={explain}
                online={order.online}
                momoClaimId={order.momo_claim_id}
                key={order.momo_claim_id ?? "no-claim"}
              />
            </div>
          )}
          {order.allowed.edit && (
            <>
              <CustomerPanel key={`customer-${order.version}`} order={order} apply={apply} canAddCustomers={canAddCustomers} explain={explain} />
              <DetailsPanel key={`details-${order.version}`} order={order} apply={apply} />
            </>
          )}
          {documents && (
            <DocumentsPanel
              orderId={order.id}
              orderNumber={order.order_number}
              orderIsOpen={OPEN_STATUSES.includes(order.status)}
              canManage={documents.canManage}
              canAttach={
                documents.canManage ||
                (Boolean(documents.canAttach) && order.source === "desk" && order.created_by !== null && order.created_by.id === documents.me)
              }
              canPrint={documents.canPrint}
              lines={order.lines}
              explain={explain}
              onChanged={() => void refresh()}
              refreshKey={documentsRefresh}
            />
          )}
          <OrderHistory orderId={order.id} version={order.version} explain={explain} />
        </div>
      )}
    </>
  );
}

function notFoundOr(error: unknown, explain: (error: unknown) => ErrorView): ErrorView {
  if (error instanceof ApiError && error.status === 404) {
    return { message: "This order was not found. It may have been collected or cancelled meanwhile.", items: [] };
  }
  return explain(error);
}

function CustomerSummary({ order, onOpenCustomer }: { order: Order; onOpenCustomer?: (id: string) => void }) {
  if (order.customer) {
    const customer = order.customer;
    return (
      <>
        {onOpenCustomer ? (
          <button type="button" className="inline-link" onClick={() => onOpenCustomer(customer.id)}>
            {customer.full_name}
          </button>
        ) : (
          <strong>{customer.full_name}</strong>
        )}
        {customer.phone && <span> · {customer.phone}</span>}
        {!customer.is_active && <span className="muted"> (archived customer)</span>}
      </>
    );
  }
  return <>{order.walk_in_name ? `${order.walk_in_name} (walk-in)` : "Walk-in"}</>;
}

// --- the customer's request (phone orders, Phase 12) ------------------------------------

/** Same rule as Order.awaiting_acceptance in backend/app/models/order.py. */
function awaitingAcceptance(order: Order): boolean {
  return order.source === "portal" && order.accepted_at === null && order.status === "received";
}

/**
 * What the customer sent from their phone: their reference, name as typed,
 * phone (only for employees who may see phone numbers), how they will pay,
 * and acceptance. Work can start only after a staff member accepts it.
 */
function PortalRequestPanel({ order }: { order: Order }) {
  const portal = order.portal;
  if (!portal) return null;

  return (
    <section className="panel">
      <h2>Customer's request</h2>
      <dl className="details">
        <dt>Request</dt>
        <dd>
          <strong>{portal.reference}</strong>
          {portal.submitted_at && <span className="muted"> · sent {formatDateTime(portal.submitted_at)}</span>}
        </dd>
        <dt>Name given</dt>
        <dd>{portal.customer_name}</dd>
        {portal.phone && (
          <>
            <dt>Phone given</dt>
            <dd>{portal.phone}</dd>
          </>
        )}
        <dt>Will pay by</dt>
        <dd>{order.payment_choice ? PAYMENT_CHOICE_LABELS[order.payment_choice] : <span className="muted">Not chosen yet</span>}</dd>
        <dt>Accepted</dt>
        <dd>
          {order.accepted_at
            ? `${formatDateTime(order.accepted_at)}${order.accepted_by ? ` by ${order.accepted_by.full_name}` : ""}`
            : <span className="muted">Not yet</span>}
        </dd>
      </dl>
      {order.payment_choice === "mobile_money" && (
        <p className="muted">
          The customer sends MoMo to the shop's number with the reference {portal.reference}. When the money arrives, record the
          payment as Mobile Money.
        </p>
      )}
      {!order.customer && order.allowed.edit && (
        <p className="muted">To keep this customer's orders together, link a customer record under Customer below.</p>
      )}
    </section>
  );
}

// --- reasons ---------------------------------------------------------------------

function ReasonField({ id, value, onChange, label }: { id: string; value: string; onChange: (value: string) => void; label?: string }) {
  return (
    <div className="field">
      <label htmlFor={id}>{label ?? "Reason"}</label>
      <textarea id={id} value={value} onChange={(event) => onChange(event.target.value)} maxLength={LIMITS.reasonMax} rows={2} />
      <p className="field__hint">
        {LIMITS.reasonMin}-{LIMITS.reasonMax} characters. Kept in the order's history.
      </p>
    </div>
  );
}

const REASON_NOTE = "Work on this order has started, so every change needs a reason.";

// --- status --------------------------------------------------------------------------

const FORWARD: Partial<Record<OrderStatus, string>> = {
  in_progress: "Start work",
  ready_for_pickup: "Mark ready for pickup",
  collected: "Mark collected",
};

function actionLabel(order: Order, option: StatusOption): string {
  if (order.status === "collected") return "Undo collection";
  if (option.reason_required) return `Move back to ${option.label}`;
  return FORWARD[option.status] ?? `Move to ${option.label}`;
}

type Pending = { kind: "status"; option: StatusOption } | { kind: "cancel" } | null;

function StatusPanel({ order, apply, hasPayments }: { order: Order; apply: Apply; hasPayments: boolean }) {
  const [pending, setPending] = useState<Pending>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(change: (version: number) => Promise<Order>, text: string) {
    setBusy(true);
    setError(null);
    const problem = await apply(change, text);
    setBusy(false);
    if (problem) setError(problem);
  }

  function move(option: StatusOption, withReason: string | null) {
    void run(
      (version) => changeOrderStatus(order.id, { to_status: option.status, version, reason: withReason }),
      `Status changed to ${option.label}.`,
    );
  }

  function confirm(event: FormEvent) {
    event.preventDefault();
    if (!pending) return;
    if (pending.kind === "cancel") {
      void run((version) => cancelOrder(order.id, { version, reason }), "Order cancelled.");
    } else {
      move(pending.option, reason);
    }
  }

  return (
    <details className="panel more-actions" open={pending !== null || undefined}>
      <summary>More actions</summary>
      <p className="muted">Moving the order forward is done in the stage panel at the top.</p>
      {pending === null && (
        <div className="button-row">
          {order.allowed.statuses.filter((option) => option.reason_required).map((option) => (
            <button
              key={option.status}
              type="button"
              className={option.reason_required ? "button button--secondary" : "button"}
              disabled={busy}
              onClick={() => {
                setError(null);
                if (option.reason_required) {
                  setReason("");
                  setPending({ kind: "status", option });
                } else {
                  move(option, null);
                }
              }}
            >
              {option.reason_required ? `${actionLabel(order, option)}…` : actionLabel(order, option)}
            </button>
          ))}
          {order.allowed.cancel && (
            <button
              type="button"
              className="button button--danger"
              disabled={busy}
              onClick={() => {
                setError(null);
                setReason("");
                setPending({ kind: "cancel" });
              }}
            >
              Cancel order…
            </button>
          )}
        </div>
      )}

      {pending !== null && (
        <form className={pending.kind === "cancel" ? "confirm" : "confirm confirm--neutral"} onSubmit={confirm} noValidate>
          <p>
            {pending.kind === "cancel"
              ? "Cancel this order? Cancelled orders are final: if the customer comes back, create a new order."
              : `${actionLabel(order, pending.option)}: say why, for the order's history.`}
          </p>
          {pending.kind === "cancel" && hasPayments && (
            <p className="warning">This order has recorded payments. Any refund must be handled outside PrintFlow and will not change its payment history.</p>
          )}
          <ReasonField id="status_reason" value={reason} onChange={setReason} label={pending.kind === "cancel" ? "Reason for cancelling" : "Reason"} />
          <div className="button-row">
            <button type="submit" className={pending.kind === "cancel" ? "button button--danger" : "button"} disabled={busy}>
              {busy ? "Saving…" : pending.kind === "cancel" ? "Yes, cancel order" : actionLabel(order, pending.option)}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setPending(null)}>
              Back
            </button>
          </div>
        </form>
      )}
      <FormError error={error} />
    </details>
  );
}

/** C2: delete an unwanted order that never took a payment (Owner and cashiers). */
function DeleteOrderPanel({ order, explain, onDeleted }: { order: Order; explain: (error: unknown) => ErrorView; onDeleted: () => void }) {
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await deleteOrder(order.id, { version: order.version, reason });
      onDeleted();
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel delete-order" aria-label="Delete order">
      {!asking ? (
        <div className="delete-order__row">
          <p className="muted">
            Not wanted? This order has no payment, so it can be deleted. It leaves the lists and reports; the audit log keeps
            the record.
          </p>
          <button type="button" className="button button--secondary button--danger-text" onClick={() => setAsking(true)}>
            Delete order…
          </button>
        </div>
      ) : (
        <form className="confirm" onSubmit={submit} noValidate>
          <p>
            Delete order <strong>{order.order_number}</strong>?{order.status !== "cancelled" && " It is cancelled first."} It
            disappears from the orders list, the dashboard and the reports. This cannot be undone.
          </p>
          <ReasonField id="delete_reason" value={reason} onChange={setReason} label="Reason for deleting" />
          <FormError error={error} />
          <div className="button-row">
            <button type="submit" className="button button--danger" disabled={busy || !reason.trim()}>
              {busy ? "Deleting…" : "Yes, delete order"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setAsking(false)}>
              Back
            </button>
          </div>
        </form>
      )}
    </section>
  );
}

// --- lines ------------------------------------------------------------------------------

type LineAction = { kind: "add" } | { kind: "edit"; line: OrderLine } | { kind: "remove"; line: OrderLine } | null;

function draftOf(line: OrderLine): DraftLine {
  return {
    ...emptyLine(),
    description: line.description,
    copies: String(line.copies),
    colour_mode: line.colour_mode ?? "black_white",
    notes: line.notes ?? "",
    pricing: line.price ? pricingFromLine(line.price) : emptyPricing(),
  };
}

/** The line's price cell: the stored price, or a "not priced" badge. */
function LinePriceCell({ line }: { line: OrderLine }) {
  if (!line.price) return <span className="badge badge--warn badge--small">Not priced</span>;
  return (
    <>
      <strong>{formatPesewas(line.price.subtotal_pesewas)}</strong>
      <span className="line-price__meta">
        {line.price.service_name} · price list {line.price.price_list_version_no}
      </span>
    </>
  );
}

function LinesPanel({ order, apply, pricing, financialLocked }: { order: Order; apply: Apply; pricing?: PricingContext; financialLocked: boolean }) {
  const [action, setAction] = useState<LineAction>(null);
  const activeCount = order.lines.filter((line) => line.removed_at === null).length;
  const canEdit = order.allowed.edit;
  // T1: after printing, only the Owner/Admin may change or remove lines.
  const linesLocked = order.allowed.lines_locked === true;
  const canChangeLines = canEdit && !linesLocked;
  const showPrices = order.pricing !== undefined;

  return (
    <section className="panel">
      <h2>Documents and work</h2>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">Document or work</th>
              <th scope="col">Copies</th>
              <th scope="col">Colour</th>
              <th scope="col">Notes</th>
              {showPrices && (
                <th scope="col" className="table__amount">
                  Price
                </th>
              )}
              {canChangeLines && (
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {order.lines.map((line) => {
              const removed = line.removed_at !== null;
              return (
                <tr key={line.id} className={removed ? "table__row--inactive" : undefined}>
                  <td>{line.line_no}</td>
                  <td>
                    {removed ? <s>{line.description}</s> : line.description}
                    {removed && <span className="badge badge--small">Removed</span>}
                    {line.price && line.price.charges.length > 0 && (
                      <details className="line-breakdown">
                        <summary>Price details</summary>
                        <ul>
                          {line.price.charges.map((charge, index) => (
                            <li key={index}>
                              {charge.label}: {charge.unit_price_pesewas !== null && `${charge.quantity} ${charge.unit} × ${formatPesewas(charge.unit_price_pesewas)} = `}
                              {formatPesewas(charge.amount_pesewas)}
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </td>
                  <td>{line.copies}</td>
                  <td>
                    {colourSummary(line) ?? "—"}
                    {line.orientation && <span className="line-orientation">{line.orientation === "landscape" ? "Landscape" : "Portrait"}</span>}
                  </td>
                  <td className="preserve-lines">{line.notes ?? ""}</td>
                  {showPrices && (
                    <td className="table__amount line-price">
                      <LinePriceCell line={line} />
                    </td>
                  )}
                  {canChangeLines && (
                    <td className="table__actions">
                      {!removed && (
                        <span className="button-row button-row--tight">
                          <button type="button" className="button button--secondary button--small" onClick={() => setAction({ kind: "edit", line })}>
                            Edit
                          </button>
                          {activeCount > 1 && !financialLocked && (
                            <button type="button" className="button button--secondary button--small" onClick={() => setAction({ kind: "remove", line })}>
                              Remove
                            </button>
                          )}
                        </span>
                      )}
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {canEdit && linesLocked && (
        <p className="muted">Files of this order were printed, so its lines are locked. Only the Owner/Admin can correct them.</p>
      )}
      {canEdit && !financialLocked && action === null && activeCount < LIMITS.maxLines && (
        <button type="button" className="button button--secondary button--icon lines-add" onClick={() => setAction({ kind: "add" })}>
          <Plus aria-hidden="true" size={16} />
          Add a line
        </button>
      )}
      {canEdit && action !== null && (
        <LineForm
          key={action.kind === "add" ? "add" : `${action.kind}-${action.line.id}`}
          order={order}
          action={action}
          apply={apply}
          pricing={showPrices ? pricing : undefined}
          onDone={() => setAction(null)}
        />
      )}
    </section>
  );
}

/** The stored choices of a priced line, in the form they are sent (to see whether they changed). */
function storedPricing(line: OrderLine, pricing: PricingContext | undefined): string | null {
  if (!line.price || !pricing) return null;
  const service = pricing.services.find((candidate) => candidate.id === line.price?.service_id);
  if (!service) return null;
  const input = toPricingInput(pricingFromLine(line.price), service, "");
  return typeof input === "string" ? null : JSON.stringify(input);
}

/** "Line 2 added (GH₵7.00)." plus a notice if the saved price differs from the estimate shown. */
function savedText(prefix: string, saved: OrderLine | undefined, estimate: number | null): string {
  if (!saved?.price) return `${prefix}.`;
  const amount = formatPesewas(saved.price.subtotal_pesewas);
  if (estimate !== null && estimate !== saved.price.subtotal_pesewas) {
    return `${prefix} (${amount}). The saved price differs from the estimate shown (${formatPesewas(estimate)}): prices changed meanwhile, or this correction kept the line's original price list. Please tell the customer.`;
  }
  return `${prefix} (${amount}).`;
}

function LineForm({ order, action, apply, pricing, onDone }: { order: Order; action: NonNullable<LineAction>; apply: Apply; pricing?: PricingContext; onDone: () => void }) {
  const [draft, setDraft] = useState<DraftLine>(() => (action.kind === "add" ? emptyLine() : draftOf(action.line)));
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const needsReason = order.allowed.edit_requires_reason;
  const withReason = needsReason ? reason : null;
  /** T3: price this line with the pages counted from its files (e.g. a Word file converted after the order was saved). */
  const [fromFiles, setFromFiles] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    let change: (version: number) => Promise<Order>;
    let message: string | ((updated: Order) => string);
    if (action.kind === "edit" && fromFiles) {
      const built = toFileLineInput(draft, "Line", pricing?.services);
      if (typeof built === "string" || built.pricing === null) {
        setError({ message: typeof built === "string" ? built : "Choose the service to price this line with.", items: [] });
        return;
      }
      const choices = built.pricing;
      const line = action.line;
      change = (version) => priceLineFromFiles(order.id, line.id, { version, pricing: choices, reason: withReason });
      message = (updated) => savedText(`Line ${line.line_no} priced from its files`, updated.lines.find((candidate) => candidate.id === line.id), null);
    } else if (action.kind === "remove") {
      change = (version) => removeOrderLine(order.id, action.line.id, { version, reason: withReason });
      message = `Line ${action.line.line_no} removed.`;
    } else {
      const input = toLineInput(draft, "Line", pricing?.services);
      if (typeof input === "string") {
        setError({ message: input, items: [] });
        return;
      }
      const estimate = draft.estimate;
      if (action.kind === "add") {
        const next = Math.max(0, ...order.lines.map((line) => line.line_no)) + 1;
        change = (version) => addOrderLine(order.id, { ...input, version, reason: withReason });
        message = (updated) => savedText(`Line ${next} added`, updated.lines.find((line) => line.line_no === next), estimate);
      } else {
        const line = action.line;
        // Send the price choices only if they changed (copies alone: the backend reprices with the stored choices).
        const pricingChanged = input.pricing != null && JSON.stringify(input.pricing) !== storedPricing(line, pricing);
        const changes = {
          ...(input.description.trim() !== line.description ? { description: input.description } : {}),
          ...(input.copies !== line.copies ? { copies: input.copies } : {}),
          ...(input.colour_mode && input.colour_mode !== line.colour_mode ? { colour_mode: input.colour_mode } : {}),
          ...((input.notes?.trim() || null) !== line.notes ? { notes: input.notes ?? null } : {}),
          ...(pricingChanged ? { pricing: input.pricing } : {}),
        };
        if (Object.keys(changes).length === 0) {
          onDone();
          return;
        }
        const repriced = pricingChanged || (line.price != null && changes.copies !== undefined);
        change = (version) => updateOrderLine(order.id, line.id, { ...changes, version, reason: withReason });
        message = (updated) =>
          repriced
            ? savedText(`Line ${line.line_no} changed`, updated.lines.find((candidate) => candidate.id === line.id), estimate)
            : `Line ${line.line_no} changed.`;
      }
    }
    setBusy(true);
    setError(null);
    const problem = await apply(change, message);
    setBusy(false);
    if (problem) setError(problem);
    else onDone();
  }

  const title =
    action.kind === "add" ? "Add a line" : action.kind === "edit" ? `Change line ${action.line.line_no}` : `Remove line ${action.line.line_no}?`;
  return (
    <form className={action.kind === "remove" ? "confirm line-form" : "subpanel line-form"} onSubmit={submit} noValidate>
      <h3>{title}</h3>
      {action.kind === "remove" ? (
        <p>
          <strong>{action.line.description}</strong> will be marked as removed. It stays visible in the order, crossed out, and its
          number is not reused.
        </p>
      ) : (
        <LineFields
          idPrefix="line_form"
          line={draft}
          onChange={setDraft}
          autoFocus
          pricing={pricing}
          allowUnpriced={action.kind === "add" || !action.line.price}
          originalVersionNo={action.kind === "edit" ? action.line.price?.price_list_version_no : null}
          onEstimate={(estimate) => setDraft((current) => ({ ...current, estimate }))}
          pagesFromFile={fromFiles}
        />
      )}
      {action.kind === "edit" && pricing && (
        <label className="checkbox">
          <input type="checkbox" checked={fromFiles} onChange={(event) => setFromFiles(event.target.checked)} />
          Count the pages from this line's files (only the service and its choices are saved)
        </label>
      )}
      {needsReason && (
        <>
          <p className="muted">{REASON_NOTE}</p>
          <ReasonField id="line_reason" value={reason} onChange={setReason} />
        </>
      )}
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className={action.kind === "remove" ? "button button--danger" : "button"} disabled={busy}>
          {busy ? "Saving…" : action.kind === "add" ? "Add line" : action.kind === "edit" ? "Save line" : "Yes, remove line"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}

// --- corrections -----------------------------------------------------------------------------

/** Change who the order is for: another customer record, or a walk-in. Kept outside other forms. */
function CustomerPanel({ order, apply, canAddCustomers, explain }: { order: Order; apply: Apply; canAddCustomers: boolean; explain: (error: unknown) => ErrorView }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"customer" | "walk_in">(order.customer ? "customer" : "walk_in");
  const [customer, setCustomer] = useState<CustomerChoice | null>(
    order.customer ? { id: order.customer.id, full_name: order.customer.full_name, phone: order.customer.phone } : null,
  );
  const [walkInName, setWalkInName] = useState(order.walk_in_name ?? "");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const needsReason = order.allowed.edit_requires_reason;

  async function save() {
    let changes: OrderChanges;
    if (mode === "customer") {
      if (!customer) {
        setError({ message: "Choose the customer, or select Walk-in.", items: [] });
        return;
      }
      if (customer.id === order.customer?.id) {
        setOpen(false);
        return;
      }
      changes = { customer_id: customer.id };
    } else {
      const name = walkInName.trim() ? walkInName : null;
      changes = { ...(order.customer ? { customer_id: null } : {}), walk_in_name: name };
    }
    setBusy(true);
    setError(null);
    const problem = await apply((version) => updateOrder(order.id, { ...changes, version, reason: needsReason ? reason : null }), "Customer changed.");
    setBusy(false);
    if (problem) setError(problem);
  }

  return (
    <section className="panel">
      <h2>Customer</h2>
      {!open ? (
        <div className="status-row">
          <p>Wrong customer chosen, or a walk-in who now has a customer record?</p>
          <button type="button" className="button button--secondary" onClick={() => setOpen(true)}>
            Change customer…
          </button>
        </div>
      ) : (
        <>
          <fieldset className="choice-group">
            <legend>Who is the order for?</legend>
            <label className="checkbox">
              <input type="radio" name="edit_customer_mode" checked={mode === "customer"} onChange={() => setMode("customer")} />
              A customer with a record
            </label>
            <label className="checkbox">
              <input type="radio" name="edit_customer_mode" checked={mode === "walk_in"} onChange={() => setMode("walk_in")} />
              Walk-in (no customer record)
            </label>
          </fieldset>
          {mode === "customer" ? (
            <CustomerPicker idPrefix="edit_order" selected={customer} onSelect={setCustomer} canAddCustomers={canAddCustomers} explain={explain} />
          ) : (
            <div className="field narrow">
              <label htmlFor="edit_order_walk_in_name">
                Name to call at pickup <span className="muted">(optional)</span>
              </label>
              <input id="edit_order_walk_in_name" value={walkInName} onChange={(event) => setWalkInName(event.target.value)} maxLength={LIMITS.walkInNameMax} autoComplete="off" />
            </div>
          )}
          {needsReason && (
            <div className="narrow">
              <p className="muted">{REASON_NOTE}</p>
              <ReasonField id="customer_reason" value={reason} onChange={setReason} />
            </div>
          )}
          <FormError error={error} />
          <div className="button-row">
            <button type="button" className="button" disabled={busy} onClick={() => void save()}>
              {busy ? "Saving…" : "Save customer"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
        </>
      )}
    </section>
  );
}

/** Collection date, urgency and customer notes. */
function DetailsPanel({ order, apply }: { order: Order; apply: Apply }) {
  const [dueDate, setDueDate] = useState(order.due_date ?? "");
  const [urgent, setUrgent] = useState(order.is_urgent);
  const [notes, setNotes] = useState(order.customer_notes ?? "");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const needsReason = order.allowed.edit_requires_reason;

  const changes: OrderChanges = {
    ...((dueDate || null) !== order.due_date ? { due_date: dueDate || null } : {}),
    ...(urgent !== order.is_urgent ? { is_urgent: urgent } : {}),
    ...((notes.trim() || null) !== order.customer_notes ? { customer_notes: notes.trim() ? notes : null } : {}),
  };
  const changed = Object.keys(changes).length > 0;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const problem = await apply((version) => updateOrder(order.id, { ...changes, version, reason: needsReason ? reason : null }), "Changes saved.");
    setBusy(false);
    if (problem) setError(problem);
  }

  return (
    <form className="panel" onSubmit={submit} noValidate>
      <h2>Collection and notes</h2>
      <div className="form-grid">
        <div className="field">
          <label htmlFor="edit_order_due_date">
            Collection date <span className="muted">(optional)</span>
          </label>
          <input id="edit_order_due_date" type="date" value={dueDate} min={todayIso()} onChange={(event) => setDueDate(event.target.value)} />
        </div>
        <label className="checkbox form-grid__checkbox">
          <input id="edit_order_urgent" type="checkbox" checked={urgent} onChange={(event) => setUrgent(event.target.checked)} />
          Urgent
        </label>
      </div>
      <div className="field">
        <label htmlFor="edit_order_notes">
          Customer notes <span className="muted">(optional)</span>
        </label>
        <textarea id="edit_order_notes" value={notes} onChange={(event) => setNotes(event.target.value)} maxLength={LIMITS.customerNotesMax} rows={3} />
      </div>
      {needsReason && changed && (
        <div className="narrow">
          <p className="muted">{REASON_NOTE}</p>
          <ReasonField id="details_reason" value={reason} onChange={setReason} />
        </div>
      )}
      <FormError error={error} />
      <button type="submit" className="button" disabled={busy || !changed}>
        {busy ? "Saving…" : "Save changes"}
      </button>
    </form>
  );
}
