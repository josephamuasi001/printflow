import { ArrowLeft, ChevronLeft, ChevronRight, ClipboardPlus } from "lucide-react";
import { useEffect, useState } from "react";

import {
  archiveCustomer,
  getCustomer,
  unarchiveCustomer,
  type CustomerRecord,
  type SamePhoneCustomer,
} from "../../../api/customers";
import { listCustomerOrders, PAGE_SIZE, type OrderPage } from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { copiesLabel, formatDate, formatDateTime, plural } from "../../../utils/format";
import { OrderBadges } from "../orders/OrderStatusBadge";
import { CustomerForm } from "./CustomerForm";

interface Props {
  customerId: string;
  /** Already-known details, shown while the latest ones load. */
  record?: CustomerRecord;
  /** Message to show on arrival, e.g. "Customer added." */
  message?: string | null;
  /** Other customers with the same phone, from the save that led here. */
  samePhone?: SamePhoneCustomer[];
  /** customers.manage: edit, archive and restore. */
  canManage: boolean;
  explain: (error: unknown) => ErrorView;
  onOpenCustomer: (id: string) => void;
  /** orders.view_all: list this customer's orders (all statuses). */
  canViewOrders: boolean;
  /** orders.manage: start a new order for this customer. */
  canCreateOrders: boolean;
  onOpenOrder: (orderId: string) => void;
  onNewOrder: (customer: CustomerRecord) => void;
  /** The customer changed: the list should reload when shown again. */
  onChanged: () => void;
  onBack: () => void;
}

/** One customer: details, editing, and archive/restore. */
export function CustomerDetail({
  customerId,
  record: known,
  message: initialMessage = null,
  samePhone: initialSame = [],
  canManage,
  explain,
  onOpenCustomer,
  canViewOrders,
  canCreateOrders,
  onOpenOrder,
  onNewOrder,
  onChanged,
  onBack,
}: Props) {
  const [record, setRecord] = useState<CustomerRecord | null>(known ?? null);
  const [message, setMessage] = useState<string | null>(initialMessage);
  const [samePhone, setSamePhone] = useState<SamePhoneCustomer[]>(initialSame);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);

  // Show the latest saved details (someone else may have edited them).
  useEffect(() => {
    let current = true;
    getCustomer(customerId).then(
      (fresh) => {
        if (current) setRecord(fresh);
      },
      (error: unknown) => {
        if (current) setLoadError(explain(error));
      },
    );
    return () => {
      current = false;
    };
  }, [customerId, explain]);

  function updated(next: CustomerRecord, text: string, same: SamePhoneCustomer[] = []) {
    setRecord(next);
    setMessage(text);
    setSamePhone(same);
    onChanged();
  }

  const back = (
    <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
      <ArrowLeft aria-hidden="true" size={16} />
      All customers
    </button>
  );

  if (record === null) {
    return (
      <>
        {back}
        <FormError error={loadError} />
        {!loadError && (
          <p className="muted" role="status">
            Loading customer…
          </p>
        )}
      </>
    );
  }

  return (
    <>
      {back}

      <section className="panel">
        <h2>{record.full_name}</h2>
        <span className="badges">
          {record.is_active ? <span className="badge badge--ok">Active</span> : <span className="badge">Archived</span>}
        </span>
        {message && <Notice>{message}</Notice>}
        <SamePhoneHint customers={samePhone} onOpen={onOpenCustomer} />
        <FormError error={loadError} />
        <dl className="details">
          <dt>Phone number</dt>
          <dd>{record.phone}</dd>
          <dt>Added</dt>
          <dd>{formatDateTime(record.created_at)}</dd>
          <dt>Last changed</dt>
          <dd>{formatDateTime(record.updated_at)}</dd>
          {record.archived_at && (
            <>
              <dt>Archived</dt>
              <dd>{formatDateTime(record.archived_at)}</dd>
            </>
          )}
        </dl>
        {canCreateOrders && record.is_active && (
          <button type="button" className="button button--icon" onClick={() => onNewOrder(record)}>
            <ClipboardPlus aria-hidden="true" size={16} />
            New order for this customer
          </button>
        )}
      </section>

      {canViewOrders && <CustomerOrders customerId={record.id} explain={explain} onOpenOrder={onOpenOrder} />}

      {canManage && record.is_active && (
        <section className="panel narrow">
          <h2>Edit details</h2>
          <CustomerForm
            key={`${record.id}-${record.updated_at}`}
            record={record}
            explain={explain}
            onSaved={(result) => updated(result.customer, "Changes saved.", result.same_phone)}
          />
        </section>
      )}

      {canManage && <ArchivePanel record={record} explain={explain} onUpdated={updated} />}
    </>
  );
}

function SamePhoneHint({ customers, onOpen }: { customers: SamePhoneCustomer[]; onOpen: (id: string) => void }) {
  if (customers.length === 0) return null;
  return (
    <div className="warning" role="status">
      <p className="warning__title">Other customers have the same phone number:</p>
      <ul className="plain-list">
        {customers.map((other) => (
          <li key={other.id}>
            <button type="button" className="inline-link" onClick={() => onOpen(other.id)}>
              {other.full_name}
            </button>{" "}
            <span className="muted">{other.phone}</span>
          </li>
        ))}
      </ul>
      <p>That is allowed (for example a parent and a student). Check that the same person was not added twice.</p>
    </div>
  );
}

interface ArchiveProps {
  record: CustomerRecord;
  explain: (error: unknown) => ErrorView;
  onUpdated: (record: CustomerRecord, message: string) => void;
}

function ArchivePanel({ record, explain, onUpdated }: ArchiveProps) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: "archive" | "restore") {
    setBusy(true);
    setError(null);
    try {
      if (action === "archive") {
        onUpdated(await archiveCustomer(record.id), "Customer archived. Their details and orders are kept.");
      } else {
        onUpdated(await unarchiveCustomer(record.id), "Customer restored.");
      }
    } catch (caught) {
      setError(explain(caught));
    }
    setConfirming(false);
    setBusy(false);
  }

  return (
    <section className="panel">
      <h2>Archive</h2>
      {!record.is_active && (
        <div className="status-row">
          <p>This customer is archived: hidden from searches and new orders, but nothing is deleted.</p>
          <button type="button" className="button" disabled={busy} onClick={() => void run("restore")}>
            {busy ? "Restoring…" : "Restore customer"}
          </button>
        </div>
      )}

      {record.is_active && !confirming && (
        <div className="status-row">
          <p>Archive a customer you no longer need in searches. Their details and orders are kept and can be restored.</p>
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(true)}>
            Archive…
          </button>
        </div>
      )}

      {record.is_active && confirming && (
        <div className="confirm" role="alertdialog" aria-labelledby="confirm-archive">
          <p id="confirm-archive">
            Archive <strong>{record.full_name}</strong>? They will no longer appear in searches or be available for new
            orders until restored.
          </p>
          <div className="button-row">
            <button type="button" className="button button--danger" disabled={busy} onClick={() => void run("archive")}>
              {busy ? "Archiving…" : "Yes, archive"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      <FormError error={error} />
    </section>
  );
}

/** The customer's orders, newest first, every status. */
function CustomerOrders({
  customerId,
  explain,
  onOpenOrder,
}: {
  customerId: string;
  explain: (error: unknown) => ErrorView;
  onOpenOrder: (orderId: string) => void;
}) {
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<OrderPage | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listCustomerOrders(customerId, offset, controller.signal).then(
      (result) => {
        setPage(result);
        setError(null);
      },
      (caught: unknown) => {
        if (caught instanceof DOMException && caught.name === "AbortError") return;
        setError(explain(caught));
      },
    );
    return () => controller.abort();
  }, [customerId, offset, explain]);

  const last = page ? page.offset + page.orders.length : 0;
  return (
    <section className="panel">
      <h2>Orders</h2>
      <FormError error={error} />
      {page === null && !error && <p className="muted">Loading orders…</p>}
      {page !== null && page.total === 0 && <p className="muted">No orders yet.</p>}
      {page !== null && page.total > 0 && (
        <>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Order number</th>
                  <th scope="col">Status</th>
                  <th scope="col">Work</th>
                  <th scope="col">Collection</th>
                  <th scope="col">Received</th>
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {page.orders.map((order) => (
                  <tr key={order.id}>
                    <td className="order-number">{order.order_number}</td>
                    <td>
                      <OrderBadges status={order.status} label={order.status_label} isUrgent={order.is_urgent} dueDate={order.due_date} />
                    </td>
                    <td>
                      {plural(order.line_count, "line")}, {copiesLabel(order.total_copies)}
                    </td>
                    <td>{formatDate(order.due_date)}</td>
                    <td>{formatDateTime(order.created_at)}</td>
                    <td className="table__actions">
                      <button type="button" className="button button--secondary button--small" onClick={() => onOpenOrder(order.id)}>
                        Open
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.total > PAGE_SIZE && (
            <div className="pager">
              <p className="muted">
                Showing {page.offset + 1}-{last} of {page.total}
              </p>
              <div className="button-row">
                <button type="button" className="button button--secondary button--small button--icon" disabled={page.offset === 0} onClick={() => setOffset(Math.max(0, page.offset - PAGE_SIZE))}>
                  <ChevronLeft aria-hidden="true" size={16} />
                  Previous
                </button>
                <button type="button" className="button button--secondary button--small button--icon" disabled={last >= page.total} onClick={() => setOffset(page.offset + PAGE_SIZE)}>
                  Next
                  <ChevronRight aria-hidden="true" size={16} />
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
