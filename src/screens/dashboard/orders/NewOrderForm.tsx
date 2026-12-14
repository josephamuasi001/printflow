import { useState, type FormEvent } from "react";

import { createOrder, LIMITS, type LineInput, type Order } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { todayIso } from "../../../utils/format";
import { CustomerPicker, type CustomerChoice } from "./CustomerPicker";
import { emptyLine, OrderLinesEditor, toLineInput, type DraftLine } from "./OrderLinesEditor";

interface Props {
  /** Start with this customer chosen (from a customer's page). */
  initialCustomer?: CustomerChoice | null;
  canAddCustomers: boolean;
  explain: (error: unknown) => ErrorView;
  onCreated: (order: Order) => void;
  onCancel: () => void;
}

type CustomerMode = "customer" | "walk_in";

/**
 * Register a new order: who it is for, one line per document, and an
 * optional collection date. The order number is given by the backend when
 * the order is saved.
 */
export function NewOrderForm({ initialCustomer = null, canAddCustomers, explain, onCreated, onCancel }: Props) {
  const [mode, setMode] = useState<CustomerMode>("customer");
  const [customer, setCustomer] = useState<CustomerChoice | null>(initialCustomer);
  const [walkInName, setWalkInName] = useState("");
  const [lines, setLines] = useState<DraftLine[]>(() => [emptyLine()]);
  const [dueDate, setDueDate] = useState("");
  const [urgent, setUrgent] = useState(false);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (mode === "customer" && !customer) {
      setError({ message: "Choose the customer, or select Walk-in for a customer without a record.", items: [] });
      return;
    }
    const inputs: LineInput[] = [];
    const problems: string[] = [];
    lines.forEach((line, index) => {
      const result = toLineInput(line, `Line ${index + 1}`);
      if (typeof result === "string") problems.push(result);
      else inputs.push(result);
    });
    if (problems.length > 0) {
      setError({ message: "Please check the lines.", items: problems });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const order = await createOrder({
        customer_id: mode === "customer" ? customer?.id : null,
        walk_in_name: mode === "walk_in" && walkInName.trim() ? walkInName : null,
        customer_notes: notes.trim() ? notes : null,
        due_date: dueDate || null,
        is_urgent: urgent,
        lines: inputs,
      });
      onCreated(order);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <>
      <section className="panel">
        <h2>New order</h2>
        <fieldset className="choice-group">
          <legend>Who is the order for?</legend>
          <label className="checkbox">
            <input type="radio" name="customer_mode" checked={mode === "customer"} onChange={() => setMode("customer")} />
            A customer with a record
          </label>
          <label className="checkbox">
            <input type="radio" name="customer_mode" checked={mode === "walk_in"} onChange={() => setMode("walk_in")} />
            Walk-in (no customer record)
          </label>
        </fieldset>

        {mode === "customer" ? (
          <CustomerPicker idPrefix="new_order" selected={customer} onSelect={setCustomer} canAddCustomers={canAddCustomers} explain={explain} />
        ) : (
          <div className="field narrow">
            <label htmlFor="new_order_walk_in_name">
              Name to call at pickup <span className="muted">(optional)</span>
            </label>
            <input
              id="new_order_walk_in_name"
              value={walkInName}
              onChange={(event) => setWalkInName(event.target.value)}
              maxLength={LIMITS.walkInNameMax}
              autoComplete="off"
            />
            <p className="field__hint">No phone number is kept for walk-in orders.</p>
          </div>
        )}
      </section>

      <form className="panel" onSubmit={submit} noValidate>
        <OrderLinesEditor lines={lines} onChange={setLines} />

        <div className="form-grid">
          <div className="field">
            <label htmlFor="new_order_due_date">
              Collection date <span className="muted">(optional)</span>
            </label>
            <input id="new_order_due_date" type="date" value={dueDate} min={todayIso()} onChange={(event) => setDueDate(event.target.value)} />
          </div>
          <label className="checkbox form-grid__checkbox">
            <input id="new_order_urgent" type="checkbox" checked={urgent} onChange={(event) => setUrgent(event.target.checked)} />
            Urgent
          </label>
        </div>

        <div className="field">
          <label htmlFor="new_order_notes">
            Customer notes <span className="muted">(optional)</span>
          </label>
          <textarea
            id="new_order_notes"
            value={notes}
            onChange={(event) => setNotes(event.target.value)}
            maxLength={LIMITS.customerNotesMax}
            rows={3}
          />
          <p className="field__hint">General instructions for the whole order. Notes for one document go on its line.</p>
        </div>

        <FormError error={error} />
        <div className="button-row">
          <button type="submit" className="button" disabled={busy}>
            {busy ? "Saving…" : "Create order"}
          </button>
          <button type="button" className="button button--secondary" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        </div>
      </form>
    </>
  );
}
