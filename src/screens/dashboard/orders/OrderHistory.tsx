import { useEffect, useState } from "react";

import { getOrderHistory, STATUS_LABELS, type OrderEvent, type OrderStatus } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { copiesLabel, formatDate, formatDateTime, plural } from "../../../utils/format";

interface Props {
  orderId: string;
  /** Reload whenever the order changes. */
  version: number;
  explain: (error: unknown) => ErrorView;
}

/** Who did what to the order, oldest first. The backend never stores names, phones or notes here. */
export function OrderHistory({ orderId, version, explain }: Props) {
  const [events, setEvents] = useState<OrderEvent[] | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let current = true;
    getOrderHistory(orderId).then(
      (result) => {
        if (current) {
          setEvents(result);
          setError(null);
        }
      },
      (caught: unknown) => {
        if (current) setError(explain(caught));
      },
    );
    return () => {
      current = false;
    };
  }, [orderId, version, explain]);

  return (
    <section className="panel">
      <h2>History</h2>
      <FormError error={error} />
      {events === null && !error && <p className="muted">Loading history…</p>}
      {events !== null && (
        <ol className="history">
          {events.map((event) => (
            <li key={event.id} className="history__item">
              <p className="history__what">{describe(event)}</p>
              {event.reason && <p className="history__reason">Reason: {event.reason}</p>}
              <p className="history__who muted">
                {event.employee ? event.employee.full_name : "Customer (from their phone)"} · {formatDateTime(event.occurred_at)}
              </p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

type Change = { from?: unknown; to?: unknown };

function asChange(value: unknown): Change | null {
  return value && typeof value === "object" ? (value as Change) : null;
}

function statusLabel(value: unknown): string {
  return typeof value === "string" && value in STATUS_LABELS ? STATUS_LABELS[value as OrderStatus] : "—";
}

function yesNo(value: unknown): string {
  return value === true ? "yes" : "no";
}

function colourLabel(value: unknown): string {
  return value === "colour" ? "colour" : value === "black_white" ? "black and white" : "—";
}

function dateLabel(value: unknown): string {
  return typeof value === "string" ? formatDate(value) : "none";
}

/** Plain-language summary of one history entry. */
export function describe(event: OrderEvent): string {
  const d = event.details ?? {};
  switch (event.event_type) {
    case "created": {
      const sent = d.source === "portal" ? "Order sent from the customer's phone" : "Order created";
      const parts = [`${sent} with ${plural(Number(d.lines ?? 0), "line")}`];
      if (d.walk_in === true) parts.push("walk-in");
      if (d.is_urgent === true) parts.push("urgent");
      if (typeof d.due_date === "string") parts.push(`collection ${formatDate(d.due_date)}`);
      return parts.join(", ") + ".";
    }
    case "edited": {
      const changes: string[] = [];
      const customer = asChange(d.customer);
      if (customer) {
        changes.push(customer.to === null ? "changed to a walk-in" : customer.from === null ? "customer record linked" : "customer changed");
      }
      if (d.walk_in_name_changed === true) changes.push("walk-in name changed");
      const due = asChange(d.due_date);
      if (due) changes.push(`collection date ${dateLabel(due.from)} → ${dateLabel(due.to)}`);
      const urgent = asChange(d.is_urgent);
      if (urgent) changes.push(`urgent ${yesNo(urgent.from)} → ${yesNo(urgent.to)}`);
      if (d.customer_notes_changed === true) changes.push("customer notes changed");
      return `Order details changed: ${changes.join(", ") || "no details"}.`;
    }
    case "line_added":
      return `Line ${String(d.line_no)} added (${copiesLabel(Number(d.copies ?? 0))}, ${colourLabel(d.colour_mode)}).`;
    case "line_changed": {
      const changes: string[] = [];
      if (d.description_changed === true) changes.push("description");
      const copies = asChange(d.copies);
      if (copies) changes.push(`copies ${String(copies.from)} → ${String(copies.to)}`);
      const colour = asChange(d.colour_mode);
      if (colour) changes.push(`colour ${colourLabel(colour.from)} → ${colourLabel(colour.to)}`);
      const colourPages = asChange(d.colour_pages);
      if (colourPages) {
        const pages = (value: unknown) => (typeof value === "string" && value ? `pages ${value.split(",").join(", ")}` : "none");
        changes.push(`colour pages ${pages(colourPages.from)} → ${pages(colourPages.to)}`);
      }
      const orientation = asChange(d.orientation);
      if (orientation) {
        const named = (value: unknown) => (value === "portrait" ? "portrait" : value === "landscape" ? "landscape" : "automatic");
        changes.push(`orientation ${named(orientation.from)} → ${named(orientation.to)}`);
      }
      if (d.notes_changed === true) changes.push("notes");
      if (d.pages_from_files === true) changes.push("priced with the pages counted from its files");
      return `Line ${String(d.line_no)} changed: ${changes.join(", ")}.`;
    }
    case "line_removed":
      return `Line ${String(d.line_no)} removed.`;
    case "status_changed":
      return `Status: ${statusLabel(event.from_status)} → ${statusLabel(event.to_status)}.`;
    case "cancelled":
      return d.rejected === true
        ? "Customer's order rejected before it was accepted."
        : `Order cancelled (was ${statusLabel(event.from_status)}).`;
    case "accepted":
      return "Customer's order accepted: work can start.";
    default:
      return "Order changed.";
  }
}
