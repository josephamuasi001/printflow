import { useEffect, useRef, useState, type FormEvent } from "react";

import {
  issuePaymentReceipt,
  recordPayment,
  type PaymentHistory,
  type PaymentMethod,
  type PaymentReceipt,
} from "../../../api/payments";
import { ApiError } from "../../../api/client";
import { MONEY_STATE_LABELS, type MoneyState } from "../../../api/money";
import { getShop, type ShopProfile } from "../../../api/shop";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { CashShiftPanel } from "./CashShiftPanel";

interface Props {
  history: PaymentHistory | null;
  loadError: ErrorView | null;
  canIssueReceipt: boolean;
  onUpdated: (history: PaymentHistory) => void;
  onChanged: () => void;
  explain: (error: unknown) => ErrorView;
  /** W3: an online order (paid in full by MoMo before printing) and the MoMo transaction ID its customer typed. */
  online?: boolean;
  momoClaimId?: string | null;
}

const MONEY_BADGE: Record<MoneyState, string> = {
  checked: "badge badge--ok",
  not_found: "badge badge--error",
  awaiting_check: "badge badge--warn",
  not_handed_over: "badge badge--warn",
};

// Short, for the payment history table (the full words are in the title).
const MONEY_SHORT: Record<MoneyState, string> = {
  checked: "Checked",
  not_found: "Not found",
  awaiting_check: "Awaiting check",
  not_handed_over: "Not handed over",
};

const METHOD_OPTIONS: { value: PaymentMethod; label: string }[] = [
  { value: "cash", label: "Cash" },
  { value: "mobile_money", label: "Mobile Money" },
  { value: "bank_transfer", label: "Bank transfer" },
];

export function OrderPaymentsPanel({ history, loadError, canIssueReceipt, onUpdated, onChanged, explain, online = false, momoClaimId = null }: Props) {
  // W3: an online customer's MoMo ID is filled in; staff check it in the MoMo statement first.
  const [method, setMethod] = useState<PaymentMethod>(momoClaimId ? "mobile_money" : "cash");
  const [amount, setAmount] = useState("");
  const [transactionId, setTransactionId] = useState(momoClaimId ?? "");
  // T4: cash was refused because no cash shift is open: offer to start one here.
  const [needsShift, setNeedsShift] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<PaymentReceipt | null>(null);
  // S3: the shop's name, contacts and receipt message head and close the receipt.
  const [shop, setShop] = useState<ShopProfile | null>(null);
  const requestKey = useRef<string | null>(null);

  useEffect(() => {
    if (!receipt) return;
    document.body.classList.add("printing-receipt");
    return () => document.body.classList.remove("printing-receipt");
  }, [receipt]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!history) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      requestKey.current ??= crypto.randomUUID();
      const updated = await recordPayment(history.order.order_id, method, amount.trim(), requestKey.current, {
        transactionId: method === "cash" ? undefined : transactionId,
      });
      requestKey.current = null;
      onUpdated(updated);
      setAmount("");
      setTransactionId("");
      setNeedsShift(false);
      setReceipt(null);
      setMessage("Payment recorded. Issue the receipt when ready; printing is never automatic.");
      onChanged();
    } catch (caught) {
      setNeedsShift(caught instanceof ApiError && caught.code === "shift_required");
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  async function showReceipt(paymentId: string) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const [issued, profile] = await Promise.all([issuePaymentReceipt(paymentId), getShop().catch(() => null)]);
      setShop(profile);
      setReceipt(issued);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  if (!history) {
    return (
      <section className="panel">
        <h2>Payments</h2>
        <FormError error={loadError} />
        {!loadError && <p className="muted" role="status">Loading payment history…</p>}
      </section>
    );
  }

  const order = history.order;
  const balance = order.balance_due_pesewas;

  return (
    <>
      <section className="panel">
        <h2>Payments</h2>
        <dl className="details">
          <dt>Order total</dt>
          <dd>{formatPesewas(order.total_pesewas)}</dd>
          <dt>Paid</dt>
          <dd>
            {formatPesewas(order.paid_pesewas)}
            {history.money_state === "awaiting_check" && <span className="muted"> – awaiting admin check</span>}
            {history.money_state === "not_found" && <span className="muted"> – part not found by admin</span>}
          </dd>
          <dt>Balance due</dt>
          <dd><strong>{formatPesewas(balance)}</strong></dd>
        </dl>
        {order.status === "cancelled" && (
          <p className="warning">This order is cancelled. Refunds are handled outside PrintFlow in this phase.</p>
        )}
        {message && <Notice>{message}</Notice>}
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

        {order.total_pesewas === null && <p className="warning">Price every line before recording a payment.</p>}
        {online && order.status !== "cancelled" && balance !== null && balance > 0 && (
          <div className="qr-outdated" role="status">
            <p>
              <strong>Online order: it must be paid in full by MoMo before printing.</strong>{" "}
              {momoClaimId
                ? `The customer says they paid with MoMo transaction ID ${momoClaimId}. Check that this payment really arrived in the shop's MoMo account, then record it below.`
                : "The customer has not sent a MoMo transaction ID yet."}
            </p>
          </div>
        )}
        {order.status !== "cancelled" && balance !== null && balance > 0 && (
          <form className="subpanel" onSubmit={submit} noValidate>
            <h3>Record a payment</h3>
            <div className="field field--short">
              <label htmlFor="payment_method">Method</label>
              <select
                id="payment_method"
                value={method}
                disabled={busy}
                onChange={(event) => {
                  requestKey.current = null;
                  setMethod(event.target.value as PaymentMethod);
                }}
              >
                {METHOD_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </div>
            <div className="field field--short">
              <label htmlFor="payment_amount">{method === "cash" ? "Cash received (GH₵)" : "Amount received (GH₵)"}</label>
              <input
                id="payment_amount"
                inputMode="decimal"
                value={amount}
                disabled={busy}
                onChange={(event) => {
                  requestKey.current = null;
                  setAmount(event.target.value);
                }}
                maxLength={12}
                autoComplete="off"
                placeholder="e.g. 25.00"
              />
              <p className="field__hint">
                {method === "cash"
                  ? "Cash over the balance is recorded as change. Partial payments are allowed."
                  : "This payment cannot exceed the remaining balance."}
              </p>
            </div>
            {method !== "cash" && (
              <div className="field field--short">
                <label htmlFor="payment_transaction_id">
                  {method === "mobile_money" ? "MoMo transaction ID" : "Transfer reference (optional)"}
                </label>
                <input
                  id="payment_transaction_id"
                  value={transactionId}
                  disabled={busy}
                  onChange={(event) => {
                    requestKey.current = null;
                    setTransactionId(event.target.value);
                  }}
                  maxLength={60}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={method === "mobile_money" ? "From the MoMo message" : ""}
                />
                {method === "mobile_money" && (
                  <p className="field__hint">Type the transaction ID from the Mobile Money message. Each ID can be used once.</p>
                )}
              </div>
            )}
            <button
              type="submit"
              className="button"
              disabled={busy || !amount.trim() || (method === "mobile_money" && !transactionId.trim())}
            >
              {busy ? "Saving…" : "Record payment"}
            </button>
          </form>
        )}
        {balance === 0 && (
          <p className="notice" role="status">
            This order is fully paid.
            {history.money_state === "awaiting_check" && " The money is awaiting the admin's check; the customer can still collect."}
          </p>
        )}

        <h3>Payment history</h3>
        {history.payments.length === 0 ? (
          <p className="muted">No payments recorded.</p>
        ) : (
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th scope="col">Date and staff</th>
                  <th scope="col">Method</th>
                  <th scope="col" className="table__amount">Received</th>
                  <th scope="col" className="table__amount">Change</th>
                  <th scope="col" className="table__amount">Applied</th>
                  <th scope="col" className="table__amount">Balance after</th>
                  {canIssueReceipt && <th scope="col"><span className="visually-hidden">Receipt</span></th>}
                </tr>
              </thead>
              <tbody>
                {history.payments.map((payment) => (
                  <tr key={payment.id}>
                    <td>
                      {formatDateTime(payment.created_at)}
                      <span className="muted payment-history__line">{payment.employee.full_name}</span>
                    </td>
                    <td>
                      {payment.method_label}
                      {payment.transaction_id && <span className="muted"> · {payment.transaction_id}</span>}
                      {/* A2: confirmed only by the admin's check. */}
                      <span className="payment-history__line">
                        <span className={`${MONEY_BADGE[payment.money_state]} badge--small-plain`} title={MONEY_STATE_LABELS[payment.money_state]}>
                          {MONEY_SHORT[payment.money_state]}
                        </span>
                      </span>
                    </td>
                    <td className="table__amount">{formatPesewas(payment.received_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(payment.change_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(payment.applied_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(payment.balance_after_pesewas)}</td>
                    {canIssueReceipt && (
                      <td className="table__actions">
                        <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => void showReceipt(payment.id)}>
                          Issue / reprint
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {receipt && (
        <section className="panel print-sheet payment-receipt" aria-label="Payment receipt">
          <div className="no-print button-row">
            <button type="button" className="button" onClick={() => window.print()}>Print receipt…</button>
            <button type="button" className="button button--secondary" onClick={() => setReceipt(null)}>Close receipt</button>
          </div>
          {shop?.name && <p className="payment-receipt__shop">{shop.name}</p>}
          {shop && (shop.location || shop.phone) && (
            <p className="muted">{[shop.location, shop.phone].filter(Boolean).join(" · ")}</p>
          )}
          <h2>Payment receipt</h2>
          <p><strong>{receipt.receipt_number}</strong></p>
          <p>Order: <strong>{receipt.order_number}</strong></p>
          <p>Customer: {receipt.customer_name || "Walk-in"}</p>
          <p>Date: {formatDateTime(receipt.created_at)}</p>
          <hr />
          <p>Method: {receipt.method_label}</p>
          {receipt.transaction_id && (
            <p>{receipt.method === "mobile_money" ? "MoMo transaction ID" : "Reference"}: {receipt.transaction_id}</p>
          )}
          <p>Amount received: {formatPesewas(receipt.received_pesewas)}</p>
          {receipt.change_pesewas > 0 && <p>Change: {formatPesewas(receipt.change_pesewas)}</p>}
          <p>Applied to order: <strong>{formatPesewas(receipt.applied_pesewas)}</strong></p>
          <p>Order total: {formatPesewas(receipt.total_pesewas)}</p>
          <p>Balance before payment: {formatPesewas(receipt.balance_before_pesewas)}</p>
          <p>Balance after payment: <strong>{formatPesewas(receipt.balance_after_pesewas)}</strong></p>
          <p>Received by: {receipt.employee_name}</p>
          <p className="muted">{shop?.receipt_footer || "Thank you."}</p>
        </section>
      )}
    </>
  );
}
