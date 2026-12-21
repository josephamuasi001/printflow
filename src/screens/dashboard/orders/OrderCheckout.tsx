/**
 * Guided workflow G5: the "tell the customer" card shown once an order is
 * ready for pickup. (The payment is accepted in the order's Payment step,
 * R1: OrderStages.tsx.)
 *
 * - The SMS is sent by staff from the shop phone; PrintFlow only prepares
 *   the text and records "sent" (no internet service). The phone number is
 *   shown only to staff who may see customer details.
 */
import { useRef, useState } from "react";

import { recordCustomerNotified, type Order } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { customerName } from "./OrderStages";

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
