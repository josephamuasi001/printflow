import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { listOrders, OPEN_STATUSES, type OrderSummary } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { OrderBadges } from "../orders/OrderStatusBadge";

interface Props {
  explain: (error: unknown) => ErrorView;
  /** pricing.view: show totals. */
  canSeePrices: boolean;
  onOpenOrder: (orderId: string) => void;
}

const REFRESH_MS = 30_000;

/**
 * Open orders customers sent from their phones (Phase 12), those waiting to
 * be accepted first. Refreshes itself every 30 seconds. Accepting, the
 * customer's details and payment are on each order's page.
 */
export function PhoneOrdersTab({ explain, canSeePrices, onOpenOrder }: Props) {
  const [orders, setOrders] = useState<OrderSummary[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<ErrorView | null>(null);

  const load = useCallback(async () => {
    try {
      const page = await listOrders({ source: "portal", statuses: OPEN_STATUSES, sort: "newest" });
      // Waiting for acceptance first; otherwise newest first (as listed).
      const sorted = [...page.orders].sort((a, b) => Number(b.awaiting_acceptance) - Number(a.awaiting_acceptance));
      setOrders(sorted);
      setTotal(page.total);
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }, [explain]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const waiting = orders?.filter((order) => order.awaiting_acceptance).length ?? 0;

  return (
    <section className="panel">
      <div className="toolbar">
        <p className="muted" role="status">
          {orders === null ? "" : waiting > 0 ? `${waiting} waiting for acceptance.` : "Nothing waiting for acceptance."}
        </p>
        <div className="toolbar__end">
          <button type="button" className="button button--secondary button--icon" onClick={() => void load()}>
            <RefreshCw aria-hidden="true" size={16} />
            Refresh
          </button>
        </div>
      </div>
      <FormError error={error} />
      {orders === null && !error && <p className="muted">Loading phone orders…</p>}
      {orders !== null && orders.length === 0 && <p className="muted">No open orders from phones.</p>}
      {orders !== null && orders.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Order number</th>
                <th scope="col">Customer</th>
                <th scope="col">Status</th>
                {canSeePrices && (
                  <th scope="col" className="table__amount">
                    Total
                  </th>
                )}
                <th scope="col">Sent</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {orders.map((order) => (
                <tr key={order.id}>
                  <td className="order-number">{order.order_number}</td>
                  <td>{order.customer ? order.customer.full_name : order.walk_in_name ?? "Walk-in"}</td>
                  <td>
                    <OrderBadges
                      status={order.status}
                      label={order.status_label}
                      isUrgent={order.is_urgent}
                      dueDate={order.due_date}
                      source={order.source}
                      online={order.online}
                      awaitingAcceptance={order.awaiting_acceptance}
                    />
                  </td>
                  {canSeePrices && (
                    <td className="table__amount">{order.total_pesewas != null ? formatPesewas(order.total_pesewas) : "—"}</td>
                  )}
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
      )}
      {orders !== null && total > orders.length && (
        <p className="muted">Showing the newest {orders.length} of {total}. Use Orders to see the rest.</p>
      )}
    </section>
  );
}
