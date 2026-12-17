/**
 * Guided workflow G5: the one-tap "Paid" checkout and the "tell the
 * customer" card shown once an order is ready for pickup.
 *
 * - "Paid" records exactly the balance the screen shows. The backend refuses
 *   it (409 balance_changed) if the balance changed in the meantime, and a
 *   double click reuses the same request key, so only one payment is made.
 *   Part payments and cash with change stay in the payments panel below.
 * - The SMS is sent by staff from the shop phone; PrintFlow only prepares
 *   the text and records "sent" (no internet service). The phone number is
 *   shown only to staff who may see customer details.
 */
import { useRef, useState, type FormEvent } from "react";

import { ApiError } from "../../../api/client";
import { recordCustomerNotified, type Order } from "../../../api/orders";
import { recordPayment, type PaymentHistory, type PaymentMethod } from "../../../api/payments";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { customerName } from "./OrderStages";

const METHODS: { value: PaymentMethod; label: string }[] = [
  { value: "cash", label: "Cash" },
  { value: "mobile_money", label: "Mobile Money" },
  { value: "bank_transfer", label: "Bank transfer" },
];

interface CheckoutProps {
  order: Order;
  explain: (error: unknown) => ErrorView;
  /** A payment was recorded (or the balance changed): load the order again. */
  onPaid: (history: PaymentHistory | null) => void;
  /** Open the full payments panel for part payments or cash with change. */
  onOtherAmount: () => void;
}

export function PaidCheckout({ order, explain, onPaid, onOtherAmount }: CheckoutProps) {
  const { progress } = order;
  const balance = progress.balance_pesewas ?? null;
  const amount = progress.balance ?? null;
  const [method, setMethod] = useState<PaymentMethod | null>(null);
  const [received, setReceived] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  // One key per "Paid" attempt: a double click or a retry after a lost reply
  // sends the same key, so the backend records the payment once.
  const requestKey = useRef<string | null>(null);

  if (balance === null || amount === null) return null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || method === null || !received || balance === null || amount === null) return;
    setBusy(true);
    setError(null);
    requestKey.current ??= crypto.randomUUID();
    try {
      const history = await recordPayment(order.id, method, amount, requestKey.current, balance);
      onPaid(history);
    } catch (caught) {
      setError(explain(caught));
      if (caught instanceof ApiError && caught.code === "balance_changed") {
        // Nothing was recorded; show the new balance and start again.
        requestKey.current = null;
        setReceived(false);
        onPaid(null);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="checkout" onSubmit={submit} noValidate>
      <p className="checkout__balance">
        Balance due: <strong>{formatPesewas(balance)}</strong>
        {progress.paid_pesewas ? <span className="muted"> (already paid {formatPesewas(progress.paid_pesewas)})</span> : null}
      </p>
      <fieldset className="checkout__methods" disabled={busy}>
        <legend>How did the customer pay?</legend>
        {METHODS.map((option) => (
          <label key={option.value} className="checkbox">
            <input
              type="radio"
              name="checkout_method"
              value={option.value}
              checked={method === option.value}
              onChange={() => {
                requestKey.current = null;
                setMethod(option.value);
              }}
            />
            {option.label}
          </label>
        ))}
      </fieldset>
      <label className="checkbox">
        <input
          type="checkbox"
          checked={received}
          disabled={busy}
          onChange={(event) => {
            requestKey.current = null;
            setReceived(event.target.checked);
          }}
        />
        I have received {formatPesewas(balance)} from the customer
      </label>
      <div className="button-row">
        <button type="submit" className="button" disabled={busy || method === null || !received}>
          {busy ? "Saving…" : "Paid"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onOtherAmount}>
          Enter a different amount
        </button>
      </div>
      <FormError error={error} />
    </form>
  );
}

/** The phone to message: the customer's record, else what the portal customer typed. */
function phoneOf(order: Order): string | null {
  return order.customer?.phone ?? order.portal?.phone ?? null;
}

export function readyMessage(order: Order): string {
  return `Hello ${customerName(order)}, your order ${order.order_number} is ready for pickup. Thank you.`;
}

interface NoticeProps {
  order: Order;
  /** This employee may see phone numbers (customers.view). */
  canSeePhone: boolean;
  apply: (change: (version: number) => Promise<Order>, message: string) => Promise<ErrorView | null>;
}

export function CustomerNotice({ order, canSeePhone, apply }: NoticeProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const text = useRef<HTMLTextAreaElement>(null);
  const sent = order.notification;

  if (sent) {
    return (
      <p className="notice" role="status">
        Customer told by SMS on {formatDateTime(sent.sent_at)}
        {sent.sent_by ? ` by ${sent.sent_by}` : ""}.
      </p>
    );
  }
  if (order.status !== "ready_for_pickup") return null;
  if (!canSeePhone) return <p className="muted">The front desk tells the customer that the order is ready.</p>;
  const phone = phoneOf(order);
  if (!phone) return <p className="muted">This order has no phone number. Tell the customer when they come in.</p>;

  const message = readyMessage(order);

  async function copy() {
    setCopied(null);
    try {
      await navigator.clipboard.writeText(message);
      setCopied("Message copied.");
    } catch {
      // Clipboard not available: select the text so Ctrl+C works.
      text.current?.select();
      setCopied("Press Ctrl+C to copy the selected message.");
    }
  }

  async function markSent() {
    setBusy(true);
    setError(null);
    const problem = await apply(() => recordCustomerNotified(order.id), "Recorded: the customer was told by SMS.");
    setBusy(false);
    if (problem) setError(problem);
  }

  return (
    <div className="subpanel customer-notice">
      <h3>Tell the customer</h3>
      <p>
        Send this SMS from the shop phone to <strong>{phone}</strong>, then confirm below.
      </p>
      <label className="visually-hidden" htmlFor="ready_message">
        Message
      </label>
      <textarea id="ready_message" ref={text} className="customer-notice__message" readOnly rows={2} value={message} />
      <div className="button-row">
        <button type="button" className="button button--secondary" onClick={() => void copy()}>
          Copy message
        </button>
        <button type="button" className="button" disabled={busy} onClick={() => void markSent()}>
          {busy ? "Saving…" : "I sent the SMS"}
        </button>
      </div>
      {copied && (
        <p className="muted" role="status">
          {copied}
        </p>
      )}
      <FormError error={error} />
    </div>
  );
}
