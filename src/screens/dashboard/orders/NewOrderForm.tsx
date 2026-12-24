import { useState, type FormEvent } from "react";

import { ApiError } from "../../../api/client";
import { getDocument, uploadDocument } from "../../../api/documents";
import { createOrder, getOrder, LIMITS, priceLineFromFiles, type LineInput, type LinePricingInput, type Order } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { todayIso } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { CustomerPicker, type CustomerChoice } from "./CustomerPicker";
import { emptyLine, OrderLinesEditor, toFileLineInput, toLineInput, type DraftLine, type PricingContext } from "./OrderLinesEditor";

interface Props {
  /** Start with this customer chosen (from a customer's page). */
  initialCustomer?: CustomerChoice | null;
  canAddCustomers: boolean;
  explain: (error: unknown) => ErrorView;
  /** Present when this employee may price lines. */
  pricing?: PricingContext;
  /** T3: may attach the customer's files (pen drive, this PC), one line per file. */
  canAttachFiles?: boolean;
  /** `priceNotice`: lines whose saved price differs from the estimate shown. */
  onCreated: (order: Order, priceNotice: string | null) => void;
  onCancel: () => void;
}

type CustomerMode = "customer" | "walk_in";

/** T3: how long to wait for an Office file's pages to be counted (converted), and how often to look. */
const COUNT_WAIT_MS = 90_000;
const COUNT_POLL_MS = 2_000;

/**
 * Register a new order: who it is for, one line per document, and an
 * optional collection date. The order number is given by the backend when
 * the order is saved.
 */
export function NewOrderForm({ initialCustomer = null, canAddCustomers, explain, pricing, canAttachFiles = false, onCreated, onCancel }: Props) {
  const [mode, setMode] = useState<CustomerMode>("customer");
  const [customer, setCustomer] = useState<CustomerChoice | null>(initialCustomer);
  const [walkInName, setWalkInName] = useState("");
  const [walkInPhone, setWalkInPhone] = useState("");
  const [lines, setLines] = useState<DraftLine[]>(() => [emptyLine()]);
  const [dueDate, setDueDate] = useState("");
  const [urgent, setUrgent] = useState(false);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (mode === "customer" && !customer) {
      setError({ message: "Choose the customer, or select Walk-in for a customer without a record.", items: [] });
      return;
    }
    if (mode === "walk_in" && walkInPhone.trim() && !walkInName.trim()) {
      setError({ message: "Enter the customer's name with their phone number.", items: [] });
      return;
    }
    const inputs: LineInput[] = [];
    // T3: per line index, the file to attach and the choices to price it with once its pages are counted.
    const files = new Map<number, { file: File; pricing: LinePricingInput | null }>();
    const problems: string[] = [];
    lines.forEach((line, index) => {
      if (line.file) {
        const result = toFileLineInput(line, `Line ${index + 1}`, pricing?.services);
        if (typeof result === "string") problems.push(result);
        else {
          inputs.push(result.line);
          files.set(index, { file: line.file, pricing: result.pricing });
        }
        return;
      }
      const result = toLineInput(line, `Line ${index + 1}`, pricing?.services);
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
        walk_in_phone: mode === "walk_in" && walkInPhone.trim() ? walkInPhone : null,
        customer_notes: notes.trim() ? notes : null,
        due_date: dueDate || null,
        is_urgent: urgent,
        lines: inputs,
      });
      const fileNotes = files.size > 0 ? await attachFiles(order, files) : [];
      const latest = files.size > 0 ? await getOrder(order.id) : order;
      const notice = [priceChanges(lines, latest), ...fileNotes].filter(Boolean).join(" ");
      onCreated(latest, notice || null);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
      setProgress(null);
    }
  }

  /**
   * T3: attach each file to its line, then price the line with the pages the
   * backend counted. Office files are counted once converted: wait a while.
   * Whatever could not be done is said, and can be finished on the order.
   */
  async function attachFiles(order: Order, files: Map<number, { file: File; pricing: LinePricingInput | null }>): Promise<string[]> {
    const notes: string[] = [];
    const attached: { index: number; documentId: string; pricing: LinePricingInput | null }[] = [];
    let done = 0;
    for (const [index, item] of files) {
      done += 1;
      setProgress(`Attaching file ${done} of ${files.size}…`);
      const line = order.lines[index];
      try {
        const document = await uploadDocument(order.id, line.id, item.file);
        attached.push({ index, documentId: document.id, pricing: item.pricing });
      } catch (caught) {
        notes.push(`Line ${index + 1}: the file was not attached (${explain(caught).message}) Attach it on the order.`);
      }
    }
    let version = order.version;
    for (const item of attached) {
      if (!item.pricing) continue;
      setProgress(`Counting the pages of line ${item.index + 1}…`);
      const priced = await priceWhenCounted(order.id, order.lines[item.index].id, item.documentId, item.pricing, version);
      if (typeof priced === "string") notes.push(`Line ${item.index + 1}: ${priced}`);
      else version = priced.version;
    }
    return notes;
  }

  async function priceWhenCounted(
    orderId: string,
    lineId: string,
    documentId: string,
    choices: LinePricingInput,
    version: number,
  ): Promise<Order | string> {
    const deadline = Date.now() + COUNT_WAIT_MS;
    for (;;) {
      try {
        return await priceLineFromFiles(orderId, lineId, { version, pricing: choices });
      } catch (caught) {
        if (caught instanceof ApiError && caught.code === "order_changed") {
          version = (await getOrder(orderId)).version;
          continue;
        }
        if (!(caught instanceof ApiError && caught.code === "pages_not_counted")) {
          return `not priced (${explain(caught).message}) Price it on the order.`;
        }
        const document = await getDocument(documentId);
        if (document.status === "conversion_failed" || Date.now() > deadline) {
          return "its pages are not counted yet (the file is still being converted). Price it on the order once it is ready.";
        }
        await new Promise((resolve) => window.setTimeout(resolve, COUNT_POLL_MS));
      }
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
            Walk-in (type their name and phone)
          </label>
        </fieldset>

        {mode === "customer" ? (
          <CustomerPicker idPrefix="new_order" selected={customer} onSelect={setCustomer} canAddCustomers={canAddCustomers} explain={explain} />
        ) : (
          <div className="form-grid walk-in-fields">
            <div className="field">
              <label htmlFor="new_order_walk_in_name">
                Name <span className="muted">(optional)</span>
              </label>
              <input
                id="new_order_walk_in_name"
                value={walkInName}
                onChange={(event) => setWalkInName(event.target.value)}
                maxLength={LIMITS.walkInNameMax}
                autoComplete="off"
              />
            </div>
            <div className="field">
              <label htmlFor="new_order_walk_in_phone">
                Phone <span className="muted">(optional)</span>
              </label>
              <input
                id="new_order_walk_in_phone"
                type="tel"
                value={walkInPhone}
                onChange={(event) => setWalkInPhone(event.target.value)}
                maxLength={30}
                autoComplete="off"
              />
            </div>
            <p className="field__hint walk-in-fields__hint">
              With a name and phone, they are added to Customers, or found there if they ordered before (same name and
              phone), so you never type them twice. Without a phone, the order stays a walk-in.
            </p>
          </div>
        )}
      </section>

      <form className="panel" onSubmit={submit} noValidate>
        <OrderLinesEditor lines={lines} onChange={setLines} pricing={pricing} canAddFiles={canAttachFiles} />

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
            {busy ? (progress ?? "Saving…") : "Create order"}
          </button>
          <button type="button" className="button button--secondary" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        </div>
      </form>
    </>
  );
}

/**
 * The backend prices every line again when the order is saved. If the price
 * list changed after the estimate was shown, say so, so the cashier can tell
 * the customer. (A comparison of two backend amounts, no calculation.)
 */
function priceChanges(drafts: DraftLine[], order: Order): string | null {
  const changes: string[] = [];
  drafts.forEach((draft, index) => {
    const saved = order.lines[index]?.price;
    if (draft.estimate !== null && saved && saved.subtotal_pesewas !== draft.estimate) {
      changes.push(`line ${index + 1}: estimated ${formatPesewas(draft.estimate)}, saved ${formatPesewas(saved.subtotal_pesewas)}`);
    }
  });
  if (changes.length === 0) return null;
  return `Prices changed since the estimate (a new price list was published meanwhile): ${changes.join("; ")}. Please tell the customer.`;
}
