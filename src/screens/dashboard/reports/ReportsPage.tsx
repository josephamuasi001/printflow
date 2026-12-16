import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import {
  getCashReport,
  getOrderProfitReport,
  type CashReport,
  type OrderProfitReport,
} from "../../../api/costs";
import type { OrderStatus } from "../../../api/orders";
import { STATUS_LABELS } from "../../../api/orders";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";

interface Props {
  refreshMe: () => Promise<void>;
}

type ReportTab = "orders" | "cash";

function localDate(year: number, month: number, day: number): string {
  return `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function currentDates(): [string, string] {
  const now = new Date();
  return [localDate(now.getFullYear(), now.getMonth() + 1, 1), localDate(now.getFullYear(), now.getMonth() + 1, now.getDate())];
}

const METHOD_LABELS: Record<string, string> = {
  cash: "Cash",
  mobile_money: "Mobile Money",
  bank_transfer: "Bank transfer",
};

export function ReportsPage({ refreshMe }: Props) {
  const [tab, setTab] = useState<ReportTab>("orders");
  const [initialFrom, initialTo] = currentDates();
  const [dateFrom, setDateFrom] = useState(initialFrom);
  const [dateTo, setDateTo] = useState(initialTo);
  const [orders, setOrders] = useState<OrderProfitReport | null>(null);
  const [cash, setCash] = useState<CashReport | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [loading, setLoading] = useState(false);

  const explain = useCallback((caught: unknown): ErrorView => {
    if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
    return describeError(caught);
  }, [refreshMe]);

  useEffect(() => {
    if (!dateFrom || !dateTo) return;
    let active = true;
    setLoading(true);
    setError(null);
    if (tab === "orders") setOrders(null);
    else setCash(null);
    const request = tab === "orders"
      ? getOrderProfitReport(dateFrom, dateTo).then((report) => active && setOrders(report))
      : getCashReport(dateFrom, dateTo).then((report) => active && setCash(report));
    request.catch((caught: unknown) => {
      if (active) setError(explain(caught));
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => {
      active = false;
    };
  }, [dateFrom, dateTo, tab, explain]);

  return (
    <>
      <section className="panel">
        <h2>Business reports</h2>
        <p className="muted">
          Order profit excludes tax and only includes orders with complete direct-cost snapshots. Cash activity is grouped by payment date and method.
        </p>
        <div className="tabs" role="tablist" aria-label="Report type">
          <button type="button" role="tab" aria-selected={tab === "orders"} className={tab === "orders" ? "tabs__tab tabs__tab--active" : "tabs__tab"} onClick={() => setTab("orders")}>Order profit</button>
          <button type="button" role="tab" aria-selected={tab === "cash"} className={tab === "cash" ? "tabs__tab tabs__tab--active" : "tabs__tab"} onClick={() => setTab("cash")}>Cash received</button>
        </div>
        <div className="toolbar">
          <div className="field field--short">
            <label htmlFor="report_date_from">From</label>
            <input id="report_date_from" type="date" value={dateFrom} max={dateTo || undefined} onChange={(event) => setDateFrom(event.target.value)} />
          </div>
          <div className="field field--short">
            <label htmlFor="report_date_to">To</label>
            <input id="report_date_to" type="date" value={dateTo} min={dateFrom || undefined} onChange={(event) => setDateTo(event.target.value)} />
          </div>
        </div>
        <FormError error={error} />
        {loading && <p className="muted" role="status">Loading report…</p>}
      </section>

      {tab === "orders" && orders && !loading && (
        <section className="panel">
          <h2>Order-based results</h2>
          <dl className="details">
            <dt>Revenue before tax</dt><dd>{formatPesewas(orders.revenue_pesewas)}</dd>
            <dt>Revenue from fully costed orders</dt><dd>{formatPesewas(orders.costed_revenue_pesewas)}</dd>
            <dt>Direct costs of fully costed orders</dt><dd>{formatPesewas(orders.direct_cost_pesewas)}</dd>
            <dt>Estimated gross profit</dt><dd><strong>{formatPesewas(orders.gross_profit_pesewas)}</strong></dd>
            <dt>Fully costed orders</dt><dd>{orders.costed_orders}</dd>
            <dt>Uncosted orders</dt><dd>{orders.uncosted_orders}</dd>
            <dt>Cancelled orders excluded</dt><dd>{orders.cancelled_orders}</dd>
          </dl>
          {orders.uncosted_orders > 0 && (
            <p className="warning" role="status">
              Profit excludes {orders.uncosted_orders} order(s) with missing direct-cost snapshots. Their costs have not been estimated.
            </p>
          )}
          {orders.cancelled_orders > 0 && (
            <p className="warning" role="status">Cancelled orders are excluded from order revenue and profit.</p>
          )}
          <div className="table-wrap">
            <table className="table table--compact">
              <thead><tr><th scope="col">Order</th><th scope="col">Created</th><th scope="col">Status</th><th scope="col" className="table__amount">Revenue</th><th scope="col" className="table__amount">Direct cost</th><th scope="col" className="table__amount">Gross profit</th><th scope="col">Uncosted lines</th></tr></thead>
              <tbody>
                {orders.orders.map((order) => (
                  <tr key={order.order_id}>
                    <th scope="row">{order.order_number}</th>
                    <td>{formatDateTime(order.created_at)}</td>
                    <td>{STATUS_LABELS[order.status as OrderStatus] ?? order.status}</td>
                    <td className="table__amount">{formatPesewas(order.revenue_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(order.direct_cost_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(order.gross_profit_pesewas)}</td>
                    <td>{order.uncosted_lines}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {orders.orders.length === 0 && <p className="muted">No orders in this date range.</p>}
        </section>
      )}

      {tab === "cash" && cash && !loading && (
        <section className="panel">
          <h2>Cash and payment activity</h2>
          <dl className="details">
            <dt>Amount received</dt><dd>{formatPesewas(cash.received_pesewas)}</dd>
            <dt>Cash change returned</dt><dd>{formatPesewas(cash.change_pesewas)}</dd>
            <dt>Amount applied to balances</dt><dd><strong>{formatPesewas(cash.applied_pesewas)}</strong></dd>
            <dt>Applied to cancelled orders</dt><dd>{formatPesewas(cash.cancelled_order_applied_pesewas)}</dd>
          </dl>
          {cash.cancelled_order_applied_pesewas > 0 && (
            <p className="warning" role="status">
              Payments on cancelled orders remain in this report. Any refunds handled outside PrintFlow are not deducted.
            </p>
          )}
          <div className="table-wrap">
            <table className="table table--compact">
              <thead><tr><th scope="col">Payment date</th><th scope="col">Method</th><th scope="col" className="table__amount">Received</th><th scope="col" className="table__amount">Change</th><th scope="col" className="table__amount">Applied</th><th scope="col" className="table__amount">Cancelled-order payments</th></tr></thead>
              <tbody>
                {cash.rows.map((row) => (
                  <tr key={`${row.payment_date}-${row.method}`}>
                    <th scope="row">{row.payment_date}</th>
                    <td>{METHOD_LABELS[row.method] ?? row.method}</td>
                    <td className="table__amount">{formatPesewas(row.received_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(row.change_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(row.applied_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(row.cancelled_order_applied_pesewas)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {cash.rows.length === 0 && <p className="muted">No payments in this date range.</p>}
        </section>
      )}
    </>
  );
}
