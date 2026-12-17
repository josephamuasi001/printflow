import { useState, type ReactNode } from "react";

import { acceptOrder, changeOrderStatus, type Order, type OrderStage } from "../../../api/orders";
import type { PaymentHistory } from "../../../api/payments";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { CustomerNotice, PaidCheckout } from "./OrderCheckout";

/**
 * Guided workflow (G4): the order's code, customer and stage always at the
 * top, and the one thing to do next. The stage comes from the backend, which
 * works it out from the order's records; this screen never decides it.
 */

type Apply = (change: (version: number) => Promise<Order>, message: string | ((order: Order) => string)) => Promise<ErrorView | null>;

interface StepView {
  key: OrderStage;
  label: string;
  state: "done" | "current" | "waiting" | "skipped";
  note?: string;
}

const STEP_ORDER: OrderStage[] = ["accept", "review", "print", "checkout", "complete"];
const STEP_LABELS: Record<string, string> = {
  accept: "Accept",
  review: "Review",
  print: "Print",
  checkout: "Checkout",
  complete: "Complete",
};

/** Position of the current stage among the five (finished orders: past the end). */
function stageIndex(stage: OrderStage): number {
  const at = STEP_ORDER.indexOf(stage);
  if (at >= 0) return at;
  return stage === "cancelled" ? -1 : STEP_ORDER.length;
}

export function stepsOf(order: Order): StepView[] {
  const { progress } = order;
  const current = stageIndex(progress.stage);
  return STEP_ORDER.map((key, index) => {
    let state: StepView["state"] = index < current ? "done" : index === current ? "current" : "waiting";
    let note: string | undefined;
    if (key === "accept" && !progress.needs_acceptance) {
      state = "skipped";
      note = "Desk order";
    }
    if (key === "print") {
      note = progress.files_required === 0 ? "Nothing to print" : `${progress.files_printed} of ${progress.files_required}`;
    }
    if (key === "checkout" && progress.fully_paid) note = "Paid";
    if (progress.stage === "cancelled") state = "waiting";
    return { key, label: STEP_LABELS[key], state, note };
  });
}

export function customerName(order: Order): string {
  return order.customer?.full_name ?? order.portal?.customer_name ?? order.walk_in_name ?? "Walk-in customer";
}

const STATE_TEXT: Record<StepView["state"], string> = {
  done: "done",
  current: "current stage",
  waiting: "not yet",
  skipped: "not needed",
};

/** Order code, customer and the five stages, kept at the top of the order. */
export function OrderStageHeader({ order, viewing, onView }: { order: Order; viewing: OrderStage | null; onView: (stage: OrderStage | null) => void }) {
  const steps = stepsOf(order);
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
        {steps.map((step, index) => {
          const selectable = step.state === "done";
          const selected = viewing === step.key;
          const className = `stage-bar__step stage-bar__step--${step.state}${selected ? " stage-bar__step--viewing" : ""}`;
          const body = (
            <>
              <span className="stage-bar__number" aria-hidden="true">
                {step.state === "done" ? "✓" : index + 1}
              </span>
              <span className="stage-bar__label">{step.label}</span>
              {step.note && <span className="stage-bar__note">{step.note}</span>}
              <span className="visually-hidden">, {STATE_TEXT[step.state]}</span>
            </>
          );
          return (
            <li key={step.key} className={className} aria-current={step.state === "current" ? "step" : undefined}>
              {selectable ? (
                <button type="button" className="stage-bar__button" onClick={() => onView(selected ? null : step.key)} aria-pressed={selected}>
                  {body}
                </button>
              ) : (
                <span className="stage-bar__button">{body}</span>
              )}
            </li>
          );
        })}
      </ol>
    </header>
  );
}

interface StagePanelProps {
  order: Order;
  apply: Apply;
  /** documents.view + printing.run: the Print stage can open the print dialog. */
  canPrint: boolean;
  /** payments.record: this person takes the money at Checkout. */
  canTakePayment: boolean;
  /** customers.view: this person sees the phone number and sends the "ready" SMS. */
  canSeePhone: boolean;
  explain: (error: unknown) => ErrorView;
  /** Checkout recorded a payment (or found the balance changed). */
  onPaid: (history: PaymentHistory | null) => void;
  /** A completed stage the user clicked to look back at (read-only). */
  viewing: OrderStage | null;
  onBackToCurrent: () => void;
  onPrintFile: (file: { id: string; name: string }) => void;
  onTakePayment: () => void;
}

/** The current stage: what it needs, and its one main action. */
export function StagePanel({
  order,
  apply,
  canPrint,
  canTakePayment,
  canSeePhone,
  explain,
  onPaid,
  viewing,
  onBackToCurrent,
  onPrintFile,
  onTakePayment,
}: StagePanelProps) {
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

  if (viewing) {
    return (
      <section className="panel stage-panel stage-panel--past" aria-live="polite">
        <h2>{STEP_LABELS[viewing]} (done)</h2>
        <p>{pastSummary(order, viewing)}</p>
        <div className="button-row">
          <button type="button" className="button button--secondary" onClick={onBackToCurrent}>
            Back to the current stage
          </button>
        </div>
      </section>
    );
  }

  let title: string;
  let body: ReactNode;
  let action: ReactNode = null;
  let extra: ReactNode = null;

  switch (progress.stage) {
    case "accept":
      title = "Accept the customer's order";
      body = "Check the files and the customer's choices below. Work can start only after the order is accepted.";
      action = order.allowed.accept ? (
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() =>
            void run((version) => acceptOrder(order.id, { version }), "Order accepted. The customer's page now says the shop accepted it.")
          }
        >
          {busy ? "Accepting…" : "Accept order"}
        </button>
      ) : (
        <p className="muted">Waiting for a staff member to accept this order.</p>
      );
      break;
    case "review":
      title = "Review the order";
      body =
        progress.files_required === 0
          ? "Check the lines below. This order has no files to print. Start work when you are ready."
          : `Check the lines and the ${progress.files_required === 1 ? "file" : `${progress.files_required} files`} below, then start work.`;
      action = allowedTo("in_progress") ? (
        <button type="button" className="button" disabled={busy} onClick={() => moveTo("in_progress", "Work started.")}>
          {busy ? "Starting…" : "Start work"}
        </button>
      ) : (
        <p className="muted">You cannot start work on this order.</p>
      );
      break;
    case "print": {
      title = "Print the files";
      body = `${progress.files_printed} of ${progress.files_required} files printed. A file counts as printed once someone confirms it came out right.`;
      const next = progress.next_file;
      if (!next) {
        action = <p className="muted">Files are printed from the documents list below.</p>;
      } else if (!next.ready) {
        action = <p className="muted">The next file, {next.name}, is still being prepared. It can be printed when it is ready.</p>;
      } else if (canPrint) {
        action = (
          <button type="button" className="button" onClick={() => onPrintFile({ id: next.id, name: next.name })}>
            Print next file: {next.name}
          </button>
        );
      } else {
        action = <p className="muted">Next to print: {next.name}. You cannot print files.</p>;
      }
      break;
    }
    case "checkout":
      title = "Checkout";
      if (!progress.is_priced) {
        body = "This order is not fully priced yet, so its payment cannot be recorded.";
        action = <p className="muted">Price every line first (front desk).</p>;
      } else if (canTakePayment) {
        body = "Everything is printed. Take the full balance, then complete the order.";
        extra = <PaidCheckout order={order} explain={explain} onPaid={onPaid} onOtherAmount={onTakePayment} />;
      } else {
        body = "Everything is printed. The customer still has to pay.";
        action = <p className="muted">Waiting for the cashier to take payment.</p>;
      }
      break;
    case "complete":
      title = "Complete the order";
      body = "Everything is printed and fully paid. Completing marks it ready for pickup and updates the customer's tracking page.";
      action = allowedTo("ready_for_pickup") ? (
        <button type="button" className="button" disabled={busy} onClick={() => moveTo("ready_for_pickup", "Order complete: ready for pickup.")}>
          {busy ? "Saving…" : "Complete order"}
        </button>
      ) : (
        <p className="muted">You cannot complete this order.</p>
      );
      break;
    case "ready":
      title = "Ready for pickup";
      body = progress.ready_at ? `Ready since ${formatDateTime(progress.ready_at)}.` : "Waiting for the customer to collect it.";
      extra = <CustomerNotice order={order} canSeePhone={canSeePhone} apply={apply} />;
      action = allowedTo("collected") ? (
        <button type="button" className="button" disabled={busy} onClick={() => moveTo("collected", "The order was collected.")}>
          {busy ? "Saving…" : "Mark collected"}
        </button>
      ) : (
        <p className="muted">The front desk hands the order over.</p>
      );
      break;
    case "collected":
      title = "Collected";
      body = order.collected_at ? `Collected on ${formatDateTime(order.collected_at)}. This order is finished.` : "This order is finished.";
      extra = <CustomerNotice order={order} canSeePhone={canSeePhone} apply={apply} />;
      break;
    case "cancelled":
    default:
      title = "Cancelled";
      body = order.cancel_reason ? `This order was cancelled. Reason: ${order.cancel_reason}` : "This order was cancelled.";
      break;
  }

  return (
    <section className="panel stage-panel" aria-live="polite">
      <h2>{title}</h2>
      <p>{body}</p>
      {extra}
      {action && <div className="button-row">{action}</div>}
      <FormError error={error} />
    </section>
  );
}

function pastSummary(order: Order, stage: OrderStage): string {
  const { progress } = order;
  switch (stage) {
    case "accept":
      return order.accepted_at
        ? `Accepted ${formatDateTime(order.accepted_at)}${order.accepted_by ? ` by ${order.accepted_by.full_name}` : ""}.`
        : "Accepted.";
    case "review":
      return "Work has started on this order.";
    case "print":
      return progress.files_required === 0 ? "This order had nothing to print." : `All ${progress.files_required} files were printed.`;
    case "checkout":
      return progress.fully_paid ? "The order is fully paid." : "Checkout is done.";
    default:
      return "Done.";
  }
}
