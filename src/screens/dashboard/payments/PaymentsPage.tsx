import { ChevronLeft, ChevronRight, RefreshCw, Search } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import { listPaymentOrders, type PaymentOrder } from "../../../api/payments";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { formatPesewas } from "../../../utils/money";
import { STATUS_LABELS, type OrderStatus } from "../../../api/orders";

interface Props {
  refreshMe: () => Promise<void>;
  onOpenOrder: (orderId: string) => void;
}

const PAGE_SIZE = 50;

export function PaymentsPage({ refreshMe, onOpenOrder }: Props) {
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [offset, setOffset] = useState(0);
  const [orders, setOrders] = useState<PaymentOrder[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<ErrorView | null>(null);
  const [reload, setReload] = useState(0);
  const explain = useCallback((caught: unknown): ErrorView => {
    if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
    return describeError(caught);
  }, [refreshMe]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearched(query.trim());
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const controller = new AbortController();
    listPaymentOrders(searched, offset, controller.signal).then(
      (page) => {
        setOrders(page.orders);
        setTotal(page.total);
        setError(null);
      },
      (caught: unknown) => {
        if (caught instanceof DOMException && caught.name === "AbortError") return;
        setOrders(null);
        setError(explain(caught));
      },
    );
    return () => controller.abort();
  }, [searched, offset, reload, explain]);

  const first = total > 0 ? offset + 1 : 0;
  const last = Math.min(offset + PAGE_SIZE, total);

  return (
    <>
      <section className="panel">
        <h2>Orders with a balance</h2>
        <p className="muted">Record deposits and later payments from an order. Collected orders with a balance remain payable.</p>
        <div className="toolbar">
          <div className="search-box">
            <Search aria-hidden="true" size={16} className="search-box__icon" />
            <label htmlFor="payment_order_search" className="visually-hidden">Search orders</label>
            <input
              id="payment_order_search"
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Order number or customer"
              maxLength={100}
              autoComplete="off"
            />
          </div>
          <button type="button" className="button button--secondary button--icon" onClick={() => setReload((count) => count + 1)}>
            <RefreshCw aria-hidden="true" size={16} />
            Refresh
          </button>
        </div>
        <FormError error={error} />
        {orders === null && !error && <p className="muted" role="status">Loading balances…</p>}
        {orders !== null && orders.length === 0 && <p className="muted">No priced orders have a balance due.</p>}
        {orders && orders.length > 0 && (
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th scope="col">Order</th>
                  <th scope="col">Customer</th>
                  <th scope="col">Status</th>
                  <th scope="col" className="table__amount">Total</th>
                  <th scope="col" className="table__amount">Paid</th>
                  <th scope="col" className="table__amount">Balance</th>
                  <th scope="col"><span className="visually-hidden">Action</span></th>
                </tr>
              </thead>
              <tbody>
                {orders.map((order) => (
                  <tr key={order.order_id}>
                    <th scope="row">{order.order_number}</th>
                    <td>{order.customer_name || "Walk-in"}</td>
                    <td>{STATUS_LABELS[order.status as OrderStatus] ?? order.status}</td>
                    <td className="table__amount">{formatPesewas(order.total_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(order.paid_pesewas)}</td>
                    <td className="table__amount"><strong>{formatPesewas(order.balance_due_pesewas)}</strong></td>
                    <td className="table__actions">
                      <button type="button" className="button button--secondary button--small" onClick={() => onOpenOrder(order.order_id)}>
                        Open order
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {orders && total > PAGE_SIZE && (
          <div className="pagination">
            <span>{first}-{last} of {total}</span>
            <button type="button" className="button button--secondary button--icon" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
              <ChevronLeft aria-hidden="true" size={16} /> Previous
            </button>
            <button type="button" className="button button--secondary button--icon" disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>
              Next <ChevronRight aria-hidden="true" size={16} />
            </button>
          </div>
        )}
      </section>
    </>
  );
}
