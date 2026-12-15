import { useEffect, useState, type FormEvent } from "react";

import { addAdjustment, LIMITS, voidAdjustment, type Adjustment, type AdjustmentKind, type Order } from "../../../api/orders";
import { getPricingSettings } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime, plural } from "../../../utils/format";
import { formatBasisPoints, formatPesewas } from "../../../utils/money";

type Apply = (change: (version: number) => Promise<Order>, message: string) => Promise<ErrorView | null>;

interface Props {
  order: Order;
  apply: Apply;
  explain: (error: unknown) => ErrorView;
  financialLocked: boolean;
  onShowSummary: () => void;
}

const KIND_OPTIONS: { value: AdjustmentKind; label: string }[] = [
  { value: "percent_discount", label: "Discount (percentage)" },
  { value: "amount_discount", label: "Discount (fixed amount)" },
  { value: "surcharge", label: "Surcharge (fixed amount)" },
];

const OWNER_NOTE =
  "Larger discounts, fixed-amount discounts and surcharges are added by an Owner/Admin signed in on their own account.";

/**
 * The order's totals and its discounts and surcharges, exactly as the backend
 * calculated them. Only shown to employees with pricing.view.
 */
export function OrderPricePanel({ order, apply, explain, financialLocked, onShowSummary }: Props) {
  const pricing = order.pricing;
  const [adding, setAdding] = useState(false);
  const [voiding, setVoiding] = useState<Adjustment | null>(null);
  if (!pricing) return null;

  const active = pricing.adjustments.filter((adjustment) => adjustment.voided_at === null);
  const voided = pricing.adjustments.filter((adjustment) => adjustment.voided_at !== null);
  const canVoid = (adjustment: Adjustment) =>
    !financialLocked && pricing.can_adjust && (adjustment.kind !== "surcharge" || pricing.adjust_unlimited);

  return (
    <section className="panel">
      <h2>Price</h2>
      {!pricing.is_priced && (
        <p className="warning">
          {plural(pricing.unpriced_lines, "line")} {pricing.unpriced_lines === 1 ? "has" : "have"} no price yet, so this order has no total.
          {order.allowed.edit ? " Edit the line and choose its service to price it." : ""}
        </p>
      )}
      {financialLocked && (
        <p className="warning">Price-affecting changes are locked while payment history is present or could not be verified.</p>
      )}
      <div className="table-wrap">
        <table className="table table--compact price-table">
          <tbody>
            <tr>
              <th scope="row">Subtotal</th>
              <td className="table__amount">{pricing.subtotal_pesewas === null ? "—" : formatPesewas(pricing.subtotal_pesewas)}</td>
              <td className="table__actions" />
            </tr>
            {active.map((adjustment) => (
              <tr key={adjustment.id}>
                <th scope="row">
                  {adjustment.kind_label}
                  {adjustment.basis_points !== null && ` (${formatBasisPoints(adjustment.basis_points)})`}
                  <span className="price-table__reason">
                    {adjustment.reason} · {adjustment.created_by.full_name}, {formatDateTime(adjustment.created_at)}
                  </span>
                </th>
                <td className="table__amount">{adjustment.effect_pesewas === null ? "—" : formatPesewas(adjustment.effect_pesewas)}</td>
                <td className="table__actions">
                  {canVoid(adjustment) && voiding === null && (
                    <button type="button" className="button button--secondary button--small" onClick={() => setVoiding(adjustment)}>
                      Void…
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {pricing.taxes.map((tax) => (
              <tr key={tax.name}>
                <th scope="row">
                  {tax.name} ({formatBasisPoints(tax.rate_basis_points)})
                </th>
                <td className="table__amount">{formatPesewas(tax.amount_pesewas)}</td>
                <td className="table__actions" />
              </tr>
            ))}
            <tr className="table__total">
              <th scope="row">Total</th>
              <td className="table__amount">{pricing.total_pesewas === null ? "Not priced" : formatPesewas(pricing.total_pesewas)}</td>
              <td className="table__actions" />
            </tr>
          </tbody>
        </table>
      </div>

      {voided.length > 0 && (
        <details className="voided">
          <summary>Voided adjustments ({voided.length})</summary>
          <ul className="plain-list">
            {voided.map((adjustment) => (
              <li key={adjustment.id}>
                <s>
                  {adjustment.kind_label}
                  {adjustment.percent !== null ? ` ${adjustment.percent} %` : ` ${formatPesewas(adjustment.amount_pesewas)}`}
                </s>{" "}
                <span className="muted">
                  ({adjustment.reason}) voided by {adjustment.voided_by?.full_name ?? "—"}, {formatDateTime(adjustment.voided_at)}: {adjustment.void_reason}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}

      {voiding && (
        <VoidForm
          key={voiding.id}
          order={order}
          adjustment={voiding}
          apply={apply}
          onDone={() => setVoiding(null)}
        />
      )}
      {adding && <AddAdjustmentForm order={order} apply={apply} explain={explain} onDone={() => setAdding(false)} />}

      {!adding && voiding === null && (
        <div className="button-row">
          {pricing.can_adjust && !financialLocked && (
            <button type="button" className="button button--secondary" onClick={() => setAdding(true)}>
              Add discount{pricing.adjust_unlimited ? " or surcharge" : ""}…
            </button>
          )}
          <button type="button" className="button button--secondary" onClick={onShowSummary}>
            Customer price summary
          </button>
        </div>
      )}
      {!pricing.adjust_unlimited && pricing.can_adjust && !adding && <p className="muted">{OWNER_NOTE}</p>}
    </section>
  );
}

function ReasonInput({ id, value, onChange }: { id: string; value: string; onChange: (value: string) => void }) {
  return (
    <div className="field">
      <label htmlFor={id}>Reason</label>
      <textarea id={id} value={value} onChange={(event) => onChange(event.target.value)} maxLength={LIMITS.reasonMax} rows={2} />
      <p className="field__hint">
        {LIMITS.reasonMin}-{LIMITS.reasonMax} characters. For staff only: never shown on the customer's price summary.
      </p>
    </div>
  );
}

function AddAdjustmentForm({ order, apply, explain, onDone }: { order: Order; apply: Apply; explain: (error: unknown) => ErrorView; onDone: () => void }) {
  const unlimited = order.pricing?.adjust_unlimited ?? false;
  const [kind, setKind] = useState<AdjustmentKind>("percent_discount");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [limit, setLimit] = useState<string | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  // Cashiers: show their limit (the backend enforces it again on save).
  useEffect(() => {
    if (unlimited) return;
    let active = true;
    getPricingSettings().then(
      (settings) => active && setLimit(settings.cashier_discount_limit_percent),
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [unlimited, explain]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!value.trim()) {
      setError({ message: kind === "percent_discount" ? "Enter the percentage, e.g. 5 or 7.5." : "Enter the amount in cedis, e.g. 5.00.", items: [] });
      return;
    }
    const valueField = kind === "percent_discount" ? { percent: value.trim() } : { amount: value.trim() };
    setBusy(true);
    setError(null);
    const label = KIND_OPTIONS.find((option) => option.value === kind)?.label.split(" (")[0] ?? "Adjustment";
    const problem = await apply((version) => addAdjustment(order.id, { version, kind, reason, ...valueField }), `${label} added.`);
    setBusy(false);
    if (problem) setError(problem);
    else onDone();
  }

  return (
    <form className="subpanel" onSubmit={submit} noValidate>
      <h3>{unlimited ? "Add a discount or surcharge" : "Add a discount"}</h3>
      {!unlimited && (
        <p className="muted">
          {limit !== null ? `You can give percentage discounts of up to ${limit} % of the subtotal on this order in total. ` : ""}
          {OWNER_NOTE}
        </p>
      )}
      {unlimited && (
        <div className="field">
          <label htmlFor="adjustment_kind">Kind</label>
          <select id="adjustment_kind" value={kind} onChange={(event) => setKind(event.target.value as AdjustmentKind)}>
            {KIND_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
      )}
      <div className="field field--short">
        <label htmlFor="adjustment_value">{kind === "percent_discount" ? "Percentage (%)" : "Amount (GH₵)"}</label>
        <input id="adjustment_value" inputMode="decimal" value={value} onChange={(event) => setValue(event.target.value)} maxLength={12} autoComplete="off" />
      </div>
      <ReasonInput id="adjustment_reason" value={reason} onChange={setReason} />
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Saving…" : "Add"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function VoidForm({ order, adjustment, apply, onDone }: { order: Order; adjustment: Adjustment; apply: Apply; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const problem = await apply((version) => voidAdjustment(order.id, adjustment.id, { version, reason }), `${adjustment.kind_label} voided.`);
    setBusy(false);
    if (problem) setError(problem);
    else onDone();
  }

  return (
    <form className="confirm" role="alertdialog" aria-labelledby="void-title" onSubmit={submit} noValidate>
      <p id="void-title">
        Void this {adjustment.kind_label.toLowerCase()} ({adjustment.effect_pesewas === null ? "—" : formatPesewas(adjustment.effect_pesewas)})? It stays
        listed as voided, with your reason.
      </p>
      <ReasonInput id="void_reason" value={reason} onChange={setReason} />
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button button--danger" disabled={busy}>
          {busy ? "Saving…" : "Yes, void it"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onDone}>
          Back
        </button>
      </div>
    </form>
  );
}
