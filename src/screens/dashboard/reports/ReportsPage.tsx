import { CalendarDays, ClipboardList, Clock, Download, PackageCheck, Wallet } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../../api/client";
import {
  getCashReport,
  getOrderProfitReport,
  getSummaryReport,
  type CashReport,
  type OrderProfitReport,
  type SummaryReport,
} from "../../../api/costs";
import type { OrderStatus } from "../../../api/orders";
import { STATUS_LABELS } from "../../../api/orders";
import { Donut, Empty, Meters, MoneyBars, StatCard, statusSlices, type Bar, type Slice } from "../../../components/Charts";
import { PageActions } from "../../../dashboard/PageActions";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { saveFile } from "../../../utils/files";
import { formatDate, formatDateTime, todayIso } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { StaffActivity } from "./StaffActivity";

interface Props {
  refreshMe: () => Promise<void>;
}

type Period = "all" | "month" | "week" | "day";
type DetailTab = "orders" | "cash" | "staff";

const PERIOD_LABELS: Record<Period, string> = {
  all: "All time",
  month: "This month",
  week: "Last 7 days",
  day: "Specific day",
};

const METHOD_LABELS: Record<string, string> = {
  cash: "Cash",
  mobile_money: "Mobile Money",
  bank_transfer: "Bank transfer",
};

/** "YYYY-MM-DD" as a calendar date, moved by `days` (no time zone shift). */
function shiftDay(isoDate: string, days: number): string {
  const [year, month, day] = isoDate.split("-").map(Number);
  const moved = new Date(Date.UTC(year, month - 1, day + days));
  return moved.toISOString().slice(0, 10);
}

/** The dates sent to the backend for a period; `null` start = all time. */
function periodDates(period: Period, day: string): [string | null, string] {
  const today = todayIso();
  if (period === "month") return [`${today.slice(0, 8)}01`, today];
  if (period === "week") return [shiftDay(today, -6), today];
  if (period === "day") return [day, day];
  return [null, today];
}

function utcDate(isoDate: string): Date {
  const [year, month, day] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day));
}

/** Bar labels: "08:00", "18 Dec", "Dec", "Dec 26", "2026". */
function bucketLabel(report: SummaryReport, key: string): string {
  if (report.granularity === "hour_block") return `${key}:00`;
  const date = utcDate(key);
  if (report.granularity === "year") return String(date.getUTCFullYear());
  if (report.granularity === "month") {
    const manyYears = report.date_from.slice(0, 4) !== report.date_to.slice(0, 4);
    return date.toLocaleDateString(undefined, { month: "short", ...(manyYears ? { year: "2-digit" } : {}), timeZone: "UTC" });
  }
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });
}

const BUCKET_WORDS: Record<SummaryReport["granularity"], string> = {
  hour_block: "in four-hour blocks",
  day: "each day",
  week: "each week (from the day shown)",
  month: "each month",
  year: "each year",
};

/**
 * Reports & Analytics (UI revamp U3, from the Figma design): one period's
 * figures from GET /reports/summary, then the detailed order-profit and cash
 * reports for the same dates, and a CSV export of all of it. Owner/Admin
 * only (reports.view); the backend checks every request.
 */
export function ReportsPage({ refreshMe }: Props) {
  const [period, setPeriod] = useState<Period>("month");
  const [day, setDay] = useState(todayIso());
  const [summary, setSummary] = useState<SummaryReport | null>(null);
  const [tab, setTab] = useState<DetailTab>("orders");
  const [orders, setOrders] = useState<OrderProfitReport | null>(null);
  const [cash, setCash] = useState<CashReport | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const explain = useCallback(
    (caught: unknown): ErrorView => {
      if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
      return describeError(caught);
    },
    [refreshMe],
  );

  const [dateFrom, dateTo] = periodDates(period, day);

  useEffect(() => {
    if (!dateTo) return;
    let active = true;
    setLoading(true);
    setError(null);
    setNotice(null);
    setOrders(null);
    setCash(null);
    getSummaryReport(dateFrom, dateTo)
      .then((report) => active && setSummary(report))
      .catch((caught: unknown) => active && setError(explain(caught)))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [dateFrom, dateTo, explain]);

  // The detailed reports follow the summary's dates (for "All time": from the first record).
  useEffect(() => {
    if (!summary || tab === "staff") return;
    let active = true;
    const request =
      tab === "orders"
        ? getOrderProfitReport(summary.date_from, summary.date_to).then((report) => active && setOrders(report))
        : getCashReport(summary.date_from, summary.date_to).then((report) => active && setCash(report));
    request.catch((caught: unknown) => active && setError(explain(caught)));
    return () => {
      active = false;
    };
  }, [summary, tab, explain]);

  async function exportReport() {
    if (!summary) return;
    setExporting(true);
    setError(null);
    try {
      const [orderReport, cashReport] = await Promise.all([
        getOrderProfitReport(summary.date_from, summary.date_to),
        getCashReport(summary.date_from, summary.date_to),
      ]);
      const csv = reportCsv(summary, orderReport, cashReport);
      saveFile(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }), `printflow-report-${summary.date_from}-to-${summary.date_to}.csv`);
      setNotice("Report saved to your Downloads folder.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setExporting(false);
    }
  }

  const range = summary
    ? summary.date_from === summary.date_to
      ? formatDate(summary.date_from)
      : `${formatDate(summary.date_from)} – ${formatDate(summary.date_to)}`
    : "…";

  return (
    <>
      <PageActions>
        <label className="date-chip date-chip--select">
          <CalendarDays size={17} aria-hidden="true" />
          <span className="visually-hidden">Reporting period</span>
          <select value={period} onChange={(event) => setPeriod(event.target.value as Period)}>
            {(Object.keys(PERIOD_LABELS) as Period[]).map((value) => (
              <option key={value} value={value}>
                {PERIOD_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
        {period === "day" && (
          <label className="date-chip date-chip--select">
            <span className="visually-hidden">Day</span>
            <input type="date" value={day} max={todayIso()} onChange={(event) => event.target.value && setDay(event.target.value)} />
          </label>
        )}
        <button type="button" className="button" onClick={() => void exportReport()} disabled={!summary || exporting || loading}>
          <Download size={16} aria-hidden="true" />
          {exporting ? "Preparing…" : "Export report"}
        </button>
      </PageActions>
      <FormError error={error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}

      <div className="range-bar">
        <span className="range-bar__dates">
          <CalendarDays size={17} aria-hidden="true" />
          {range}
        </span>
        <span className="muted">{period === "all" ? "Since the first recorded order or payment" : PERIOD_LABELS[period]}</span>
      </div>

      {loading && !summary && <p className="muted">Loading the report…</p>}
      {summary && <Summary report={summary} />}

      <section className="panel panel--flush">
        <header className="panel__header">
          <div>
            <h2>Detailed reports</h2>
            <p className="muted">
              Order profit excludes tax and only counts orders with complete direct-cost snapshots. Cash activity is grouped by payment date and method.
            </p>
          </div>
        </header>
        <div className="tabs tabs--inset" role="tablist" aria-label="Report type">
          <button type="button" role="tab" aria-selected={tab === "orders"} className={tab === "orders" ? "tabs__tab tabs__tab--active" : "tabs__tab"} onClick={() => setTab("orders")}>
            Order profit
          </button>
          <button type="button" role="tab" aria-selected={tab === "cash"} className={tab === "cash" ? "tabs__tab tabs__tab--active" : "tabs__tab"} onClick={() => setTab("cash")}>
            Cash received
          </button>
          <button type="button" role="tab" aria-selected={tab === "staff"} className={tab === "staff" ? "tabs__tab tabs__tab--active" : "tabs__tab"} onClick={() => setTab("staff")}>
            Staff
          </button>
        </div>
        <div className="panel__body">
          {tab === "orders" && (orders ? <OrderProfit report={orders} /> : <p className="muted">Loading…</p>)}
          {tab === "cash" && (cash ? <CashActivity report={cash} /> : <p className="muted">Loading…</p>)}
          {tab === "staff" && summary && (
            // The staff report covers at most a year: "All time" shows the latest 366 days.
            <StaffActivity
              dateFrom={summary.date_from < shiftDay(summary.date_to, -365) ? shiftDay(summary.date_to, -365) : summary.date_from}
              dateTo={summary.date_to}
              explain={explain}
            />
          )}
        </div>
      </section>
    </>
  );
}

function Summary({ report }: { report: SummaryReport }) {
  const bars: Bar[] = report.buckets.map((bucket) => ({ label: bucketLabel(report, bucket.key), pesewas: bucket.applied_pesewas }));
  const methods: Slice[] = report.methods.map((method, i) => ({
    key: method.method,
    label: method.method_label,
    value: method.payments,
    colour: `series-${Math.min(i + 1, 4)}`,
    note: formatPesewas(method.applied_pesewas),
  }));
  const services = report.services.map((service) => ({
    key: service.kind === "service" ? (service.service_id ?? "") : service.kind,
    label: service.kind === "service" ? (service.name ?? "Service") : service.kind === "other" ? "Other services" : "Work not from the price list",
    value: service.lines,
    detail: `${service.lines} line${service.lines === 1 ? "" : "s"} · ${service.copies} cop${service.copies === 1 ? "y" : "ies"}`,
  }));
  return (
    <>
      <ul className="stat-grid" aria-label="This period in numbers">
        <StatCard icon={Wallet} tone="blue" label="Total revenue" value={report.revenue_pesewas} format={formatPesewas} caption={`${report.payments} payment${report.payments === 1 ? "" : "s"} received in this period`} />
        <StatCard icon={ClipboardList} tone="violet" label="Total orders" value={report.orders} caption="Orders taken in this period" />
        <StatCard icon={Clock} tone="amber" label="Waiting to start" value={report.status_counts.received ?? 0} caption="Of this period's orders, not started yet" />
        <StatCard icon={PackageCheck} tone="green" label="Handed over" value={report.collected} caption="Orders collected in this period" />
      </ul>
      <MoneyCheckLine report={report} />
      <div className="overview-grid overview-grid--charts">
        <MoneyBars title="Revenue overview" subtitle={`Money received ${BUCKET_WORDS[report.granularity]}.`} bars={bars} />
        <Donut title="Order distribution" subtitle="Where this period's orders are now." caption="orders" slices={statusSlices(report.status_counts as Partial<Record<OrderStatus, number>>)} />
      </div>
      <div className="overview-grid overview-grid--halves">
        <Meters
          title="Most popular services"
          subtitle="Order lines in this period (cancelled orders left out)."
          meters={services}
          empty={<Empty title="No order lines" text="Services used in this period will appear here." />}
        />
        {methods.length ? (
          <Donut title="Payment methods" subtitle="Payments received in this period." caption="payments" slices={methods} />
        ) : (
          <section className="panel">
            <h2>Payment methods</h2>
            <Empty title="No payments" text="Payments received in this period will appear here." />
          </section>
        )}
      </div>
    </>
  );
}

function OrderProfit({ report }: { report: OrderProfitReport }) {
  return (
    <>
      <dl className="details">
        <dt>Revenue before tax</dt><dd>{formatPesewas(report.revenue_pesewas)}</dd>
        <dt>Revenue from fully costed orders</dt><dd>{formatPesewas(report.costed_revenue_pesewas)}</dd>
        <dt>Direct costs of fully costed orders</dt><dd>{formatPesewas(report.direct_cost_pesewas)}</dd>
        <dt>Estimated gross profit</dt><dd><strong>{formatPesewas(report.gross_profit_pesewas)}</strong></dd>
        <dt>Fully costed orders</dt><dd>{report.costed_orders}</dd>
        <dt>Uncosted orders</dt><dd>{report.uncosted_orders}</dd>
        <dt>Cancelled orders excluded</dt><dd>{report.cancelled_orders}</dd>
      </dl>
      {report.uncosted_orders > 0 && (
        <p className="warning" role="status">
          Profit excludes {report.uncosted_orders} order(s) with missing direct-cost snapshots. Their costs have not been estimated.
        </p>
      )}
      {report.cancelled_orders > 0 && <p className="warning" role="status">Cancelled orders are excluded from order revenue and profit.</p>}
      {report.orders.length === 0 ? (
        <Empty title="No orders" text="No orders in this period." />
      ) : (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead><tr><th scope="col">Order</th><th scope="col">Created</th><th scope="col">Status</th><th scope="col" className="table__amount">Revenue</th><th scope="col" className="table__amount">Direct cost</th><th scope="col" className="table__amount">Gross profit</th><th scope="col">Uncosted lines</th></tr></thead>
            <tbody>
              {report.orders.map((order) => (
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
      )}
    </>
  );
}

function CashActivity({ report }: { report: CashReport }) {
  return (
    <>
      <dl className="details">
        <dt>Amount received</dt><dd>{formatPesewas(report.received_pesewas)}</dd>
        <dt>Cash change returned</dt><dd>{formatPesewas(report.change_pesewas)}</dd>
        <dt>Amount applied to balances</dt><dd><strong>{formatPesewas(report.applied_pesewas)}</strong></dd>
        <dt>Applied to cancelled orders</dt><dd>{formatPesewas(report.cancelled_order_applied_pesewas)}</dd>
      </dl>
      {report.cancelled_order_applied_pesewas > 0 && (
        <p className="warning" role="status">
          Payments on cancelled orders remain in this report. Any refunds handled outside PrintFlow are not deducted.
        </p>
      )}
      {report.rows.length === 0 ? (
        <Empty title="No payments" text="No payments in this period." />
      ) : (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead><tr><th scope="col">Payment date</th><th scope="col">Method</th><th scope="col" className="table__amount">Received</th><th scope="col" className="table__amount">Change</th><th scope="col" className="table__amount">Applied</th><th scope="col" className="table__amount">Cancelled-order payments</th></tr></thead>
            <tbody>
              {report.rows.map((row) => (
                <tr key={`${row.payment_date}-${row.method}`}>
                  <th scope="row">{formatDate(row.payment_date)}</th>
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
      )}
    </>
  );
}

// --- CSV export ---------------------------------------------------------------------------------------

/** Amounts in the CSV: "1234.50" (GHS, no symbol or separators); exact, from whole pesewas. */
function csvAmount(pesewas: number | null): string {
  if (pesewas === null) return "";
  return formatPesewas(pesewas).replace("GH₵", "").replace(/,/g, "");
}

/**
 * One CSV cell. Quotes when needed, and a leading = + - @ (or tab/CR) is
 * prefixed with ' so a spreadsheet never runs it as a formula. Amounts are
 * written by csvAmount and are safe as numbers.
 */
function cell(value: string | number, numeric = false): string {
  let text = String(value);
  if (!numeric && /^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function row(...values: (string | number)[]): string {
  return values.map((value) => cell(value)).join(",");
}

function amountRow(label: string, ...amounts: (number | null)[]): string {
  return [cell(label), ...amounts.map((amount) => cell(csvAmount(amount), true))].join(",");
}

/** A3: how much of the period's revenue the admin has checked. */
function MoneyCheckLine({ report }: { report: SummaryReport }) {
  const states = report.money_states;
  if (!states || report.revenue_pesewas === 0) return null;
  const awaiting = (states.awaiting_check ?? 0) + (states.not_handed_over ?? 0);
  const notFound = states.not_found ?? 0;
  return (
    <p className={awaiting > 0 || notFound > 0 ? "warning" : "notice"} role="status">
      Of this revenue: <strong>{formatPesewas(states.checked ?? 0)}</strong> checked by the admin
      {awaiting > 0 && <> · <strong>{formatPesewas(awaiting)}</strong> awaiting the admin's check</>}
      {notFound > 0 && <> · <strong>{formatPesewas(notFound)}</strong> not found by the admin</>}.
    </p>
  );
}

/** No customer names or phones: order numbers, dates, statuses and amounts only. */
function reportCsv(summary: SummaryReport, orders: OrderProfitReport, cash: CashReport): string {
  const lines: string[] = [
    row("PrintFlow report"),
    row("From", summary.date_from),
    row("To", summary.date_to),
    "",
    row("Summary", "Value"),
    amountRow("Revenue received (GHS)", summary.revenue_pesewas),
    row("Payments", summary.payments),
    row("Orders taken", summary.orders),
    ...Object.entries(summary.status_counts).map(([status, count]) => row(`Orders now ${STATUS_LABELS[status as OrderStatus] ?? status}`, count)),
    row("Orders collected in the period", summary.collected),
    amountRow("Revenue checked by the admin (GHS)", summary.money_states?.checked ?? 0),
    amountRow("Revenue awaiting the admin's check (GHS)", (summary.money_states?.awaiting_check ?? 0) + (summary.money_states?.not_handed_over ?? 0)),
    amountRow("Revenue the admin did not find (GHS)", summary.money_states?.not_found ?? 0),
    "",
    row("Money received by period", "Revenue (GHS)"),
    ...summary.buckets.map((bucket) => amountRow(summary.granularity === "hour_block" ? `${summary.date_from} ${bucket.key}:00` : bucket.key, bucket.applied_pesewas)),
    "",
    row("Payment method", "Payments", "Applied (GHS)"),
    ...summary.methods.map((method) => [cell(method.method_label), cell(method.payments), cell(csvAmount(method.applied_pesewas), true)].join(",")),
    "",
    row("Service", "Order lines", "Copies"),
    ...summary.services.map((service) =>
      row(service.kind === "service" ? (service.name ?? "Service") : service.kind === "other" ? "Other services" : "Work not from the price list", service.lines, service.copies),
    ),
    "",
    row("Order", "Created", "Status", "Revenue before tax (GHS)", "Direct cost (GHS)", "Gross profit (GHS)", "Uncosted lines"),
    ...orders.orders.map((order) =>
      [
        cell(order.order_number),
        cell(order.created_at),
        cell(STATUS_LABELS[order.status as OrderStatus] ?? order.status),
        cell(csvAmount(order.revenue_pesewas), true),
        cell(csvAmount(order.direct_cost_pesewas), true),
        cell(csvAmount(order.gross_profit_pesewas), true),
        cell(order.uncosted_lines),
      ].join(","),
    ),
    amountRow("Estimated gross profit (fully costed orders)", orders.gross_profit_pesewas),
    "",
    row("Payment date", "Method", "Received (GHS)", "Change (GHS)", "Applied (GHS)", "Applied to cancelled orders (GHS)"),
    ...cash.rows.map((line) =>
      [
        cell(line.payment_date),
        cell(METHOD_LABELS[line.method] ?? line.method),
        cell(csvAmount(line.received_pesewas), true),
        cell(csvAmount(line.change_pesewas), true),
        cell(csvAmount(line.applied_pesewas), true),
        cell(csvAmount(line.cancelled_order_applied_pesewas), true),
      ].join(","),
    ),
  ];
  return lines.join("\r\n") + "\r\n";
}
