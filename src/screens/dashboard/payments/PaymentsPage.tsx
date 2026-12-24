import { ChevronLeft, ChevronRight, ClipboardList, ExternalLink, RefreshCw, Search } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import { getOrderPayments, listPaymentOrders, type PaymentHistory, type PaymentOrder } from "../../../api/payments";
import { STATUS_LABELS, type OrderStatus } from "../../../api/orders";
import { ChartPanel, Empty } from "../../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { PageActions } from "../../../dashboard/PageActions";
import { formatPesewas } from "../../../utils/money";
import { CashShiftPanel } from "./CashShiftPanel";
import { OrderPaymentsPanel } from "./OrderPaymentsPanel";

interface Props {
  refreshMe: () => Promise<void>;
  onOpenOrder: (orderId: string) => void;
  canIssueReceipt: boolean;
}

const PAGE_SIZE = 50;

/**
 * Payment Management (Figma): the queue of orders with a balance on the left,
 * the chosen order's payments on the right (record a payment, issue receipts:
 * the same panel and backend checks as on the order page).
 */
export function PaymentsPage({ refreshMe, onOpenOrder, canIssueReceipt }: Props) {
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [offset, setOffset] = useState(0);
  const [orders, setOrders] = useState<PaymentOrder[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<ErrorView | null>(null);
  const [reload, setReload] = useState(0);
  const [chosen, setChosen] = useState<string | null>(null);
  const [history, setHistory] = useState<PaymentHistory | null>(null);
  const [historyError, setHistoryError] = useState<ErrorView | null>(null);

  const explain = useCallback(
    (caught: unknown): ErrorView => {
      if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
      return describeError(caught);
    },
    [refreshMe],
  );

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

  // The first order is chosen until staff pick another (Figma).
  const selected = chosen ?? orders?.[0]?.order_id ?? null;
  useEffect(() => {
    if (!selected) {
      setHistory(null);
      return;
    }
    let active = true;
    setHistoryError(null);
    getOrderPayments(selected).then(
      (result) => active && setHistory(result),
      (caught: unknown) => {
        if (!active) return;
        setHistory(null);
        setHistoryError(explain(caught));
      },
    );
    return () => {
      active = false;
    };
  }, [selected, explain]);

  const first = total > 0 ? offset + 1 : 0;
  const last = Math.min(offset + PAGE_SIZE, total);

  return (
    <>
      <PageActions>
        <button type="button" className="button button--secondary" onClick={() => setReload((count) => count + 1)}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
      </PageActions>
      <FormError error={error} />
      <CashShiftPanel explain={explain} refreshKey={reload} />

      <div className="workspace">
        <section className="panel panel--flush">
          <header className="panel__header">
            <div>
              <h2>Payment queue</h2>
              <p className="muted">{total === 1 ? "1 order with a balance" : `${total} orders with a balance`}</p>
            </div>
          </header>
          <div className="panel-search panel-search--tight">
            <div className="search-box">
              <Search aria-hidden="true" size={16} className="search-box__icon" />
              <label htmlFor="payment_order_search" className="visually-hidden">
                Search orders
              </label>
              <input
                id="payment_order_search"
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Order number or customer…"
                maxLength={100}
                autoComplete="off"
              />
            </div>
          </div>
          {orders === null && !error && (
            <p className="muted panel__body" role="status">
              Loading balances…
            </p>
          )}
          {orders !== null && orders.length === 0 && <Empty title="Nothing to collect" text="No priced orders have a balance due." />}
          {orders && orders.length > 0 && (
            <ul className="queue">
              {orders.map((order) => (
                <li key={order.order_id}>
                  <button type="button" className="queue__item" aria-pressed={order.order_id === selected} onClick={() => setChosen(order.order_id)}>
                    <ClipboardList size={18} aria-hidden="true" className="queue__icon" />
                    <span className="queue__text">
                      <span className="queue__title">{order.order_number}</span>
                      <span className="queue__detail">
                        {order.customer_name || "Walk-in"} · {STATUS_LABELS[order.status as OrderStatus] ?? order.status}
                      </span>
                    </span>
                    <span className="queue__amount">{formatPesewas(order.balance_due_pesewas)}</span>
                    <ChevronRight size={15} aria-hidden="true" className="queue__icon" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          {orders && total > PAGE_SIZE && (
            <div className="panel-pagination">
              <span>
                {first}–{last} of {total}
              </span>
              <div className="button-row">
                <button type="button" className="button button--secondary button--small button--icon" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                  <ChevronLeft aria-hidden="true" size={16} /> Previous
                </button>
                <button type="button" className="button button--secondary button--small button--icon" disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>
                  Next <ChevronRight aria-hidden="true" size={16} />
                </button>
              </div>
            </div>
          )}
        </section>

        <div className="workspace__detail">
          {selected && history && (
            <ChartPanel
              title={`Payment · ${history.order.order_number}`}
              subtitle={history.order.customer_name || "Walk-in"}
              action={
                <button type="button" className="button button--secondary button--small" onClick={() => onOpenOrder(history.order.order_id)}>
                  <ExternalLink size={15} aria-hidden="true" /> Order details
                </button>
              }
            >
              <dl className="facts">
                <div>
                  <dt>Status</dt>
                  <dd>{STATUS_LABELS[history.order.status as OrderStatus] ?? history.order.status}</dd>
                </div>
                <div>
                  <dt>Order total</dt>
                  <dd>{formatPesewas(history.order.total_pesewas)}</dd>
                </div>
                <div>
                  <dt>Paid so far</dt>
                  <dd>{formatPesewas(history.order.paid_pesewas)}</dd>
                </div>
                <div>
                  <dt>Balance due</dt>
                  <dd className="facts__strong">{formatPesewas(history.order.balance_due_pesewas)}</dd>
                </div>
              </dl>
            </ChartPanel>
          )}
          {selected && !history && !historyError && (
            <section className="panel">
              <p className="muted" role="status">
                Loading payments…
              </p>
            </section>
          )}
          {selected && (history || historyError) && (
            <div id="order-payments">
              <OrderPaymentsPanel
                history={history}
                loadError={historyError}
                canIssueReceipt={canIssueReceipt}
                onUpdated={setHistory}
                onChanged={() => setReload((count) => count + 1)}
                explain={explain}
              />
            </div>
          )}
          {!selected && orders !== null && (
            <section className="panel">
              <Empty title="No order chosen" text="Orders with a balance appear in the queue on the left." />
            </section>
          )}
        </div>
      </div>
    </>
  );
}
