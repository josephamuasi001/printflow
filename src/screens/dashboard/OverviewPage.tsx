import {
  BanknoteCheck,
  ArrowRight,
  BarChart3,
  CalendarDays,
  CheckCircle2,
  CircleDollarSign,
  ClipboardList,
  Clock,
  Inbox,
  PackageCheck,
  TriangleAlert,
  Printer,
  RefreshCw,
  Wallet,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../api/auth";
import { getToday, type PrintedUnpaid, type TodayActivity, type TodayOverview, type TodayPayment } from "../../api/dashboard";
import { STATUS_LABELS } from "../../api/orders";
import type { MoneyCheckWarning } from "../../api/money";
import type { PrintWatchWarning } from "../../api/printWatch";
import { ChartPanel, Donut, Empty, MoneyBars, StatCard, statusSlices, type Tone } from "../../components/Charts";
import { PageActions } from "../../dashboard/PageActions";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import type { SectionId } from "../../dashboard/sections";
import { formatDate, formatDateTime } from "../../utils/format";
import { formatPesewas } from "../../utils/money";
import { GettingStartedCard } from "./GettingStartedCard";
import { OrderBadges } from "./orders/OrderStatusBadge";

interface Props {
  employee: Employee;
  onOpen: (id: SectionId) => void;
  onOpenOrder: (orderId: string) => void;
}

/** The figures refresh on their own while the start page is open. */
const REFRESH_MS = 60_000;

/**
 * The daily overview (UI revamp U2, from the Figma "Daily overview").
 * Everything comes from GET /dashboard/today; cards whose figures this
 * employee may not see (the backend sends null) are left out.
 */
export function OverviewPage({ employee, onOpen, onOpenOrder }: Props) {
  const [today, setToday] = useState<TodayOverview | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setToday(await getToday());
      setError(null);
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const canReport = employee.permissions.includes("reports.view");
  const isOwner = employee.permissions.includes("settings.manage");

  return (
    <>
      <PageActions>
        <span className="date-chip">
          <CalendarDays size={17} aria-hidden="true" />
          {today ? <time dateTime={today.day}>{formatDate(today.day)}</time> : "Today"}
        </span>
        <button type="button" className="button button--secondary" onClick={() => void load()} disabled={loading}>
          <RefreshCw size={16} aria-hidden="true" className={loading ? "spin" : undefined} />
          Refresh
        </button>
        {canReport && (
          <button type="button" className="button" onClick={() => onOpen("reports")}>
            <BarChart3 size={16} aria-hidden="true" />
            View reports
          </button>
        )}
      </PageActions>
      {isOwner && <GettingStartedCard onOpen={onOpen} />}
      <FormError error={error} />
      {today && <Overview today={today} onOpen={onOpen} onOpenOrder={onOpenOrder} />}
      {!today && !error && <p className="muted">Loading today's figures…</p>}
    </>
  );
}

function Overview({
  today,
  onOpen,
  onOpenOrder,
}: {
  today: TodayOverview;
  onOpen: (id: SectionId) => void;
  onOpenOrder: (orderId: string) => void;
}) {
  const counts = today.status_counts;
  const money = today.revenue_pesewas !== null && today.revenue_blocks !== null;
  const showTotals = today.recent_orders.some((o) => o.total_pesewas !== null);
  return (
    <>
      {today.money_check && <MoneyCheckLine warning={today.money_check} onOpen={onOpen} />}
      {today.print_watch && <OutsidePrintsWarning warning={today.print_watch} onOpen={onOpen} />}
      {today.printed_unpaid && today.printed_unpaid.length > 0 && (
        <PrintedUnpaidWarning rows={today.printed_unpaid} onOpenOrder={onOpenOrder} />
      )}
      <ul className="stat-grid" aria-label="Today in numbers">
        {money && (
          <StatCard
            icon={Wallet}
            tone="blue"
            label="Revenue today"
            value={today.revenue_pesewas ?? 0}
            format={formatPesewas}
            caption={`${today.payments_today ?? 0} payment${today.payments_today === 1 ? "" : "s"} received today`}
          />
        )}
        <StatCard icon={ClipboardList} tone="violet" label="Orders today" value={today.orders_today} caption="New orders from the counter and phones" />
        <StatCard icon={Clock} tone="amber" label="Waiting to start" value={counts.received ?? 0} caption="Of today's orders, not started yet" />
        {today.collected_today !== null ? (
          <StatCard icon={PackageCheck} tone="green" label="Handed over" value={today.collected_today} caption="Orders collected today" />
        ) : (
          <StatCard icon={CheckCircle2} tone="green" label="Ready for pickup" value={counts.ready_for_pickup ?? 0} caption="Of today's orders" />
        )}
      </ul>

      <div className={money ? "overview-grid overview-grid--charts" : "overview-grid"}>
        {money && (
          <MoneyBars
            title="Today's revenue"
            subtitle={`Money received, in ${today.block_hours}-hour blocks.`}
            bars={(today.revenue_blocks ?? []).map((pesewas, i) => ({
              label: `${String(i * today.block_hours).padStart(2, "0")}:00`,
              pesewas,
            }))}
          />
        )}
        <Donut
          title="Today's orders by status"
          subtitle="Where today's orders are now."
          caption="orders today"
          slices={statusSlices(counts)}
        />
      </div>

      <div className="overview-grid overview-grid--lists">
        <section className="panel panel--flush">
          <header className="panel__header">
            <div>
              <h2>Today's orders</h2>
              <p className="muted">The newest orders taken today.</p>
            </div>
            <button type="button" className="button button--ghost button--small" onClick={() => onOpen("orders")}>
              View all orders <ArrowRight size={16} aria-hidden="true" />
            </button>
          </header>
          {today.recent_orders.length === 0 ? (
            <Empty title="No orders today" text="Orders taken today will appear here." />
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Order</th>
                    <th scope="col">Customer</th>
                    <th scope="col">Status</th>
                    {showTotals && (
                      <th scope="col" className="numeric">
                        Total
                      </th>
                    )}
                    <th scope="col">
                      <span className="visually-hidden">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {today.recent_orders.map((order) => (
                    <tr key={order.id}>
                      <td className="order-number">{order.order_number}</td>
                      <td>{order.customer_name ?? "—"}</td>
                      <td>
                        <OrderBadges
                          status={order.status}
                          label={STATUS_LABELS[order.status]}
                          isUrgent={order.is_urgent}
                          dueDate={null}
                          source={order.source}
                          online={order.online}
                        />
                      </td>
                      {showTotals && (
                        <td className="numeric">{order.total_pesewas === null ? "Not priced" : formatPesewas(order.total_pesewas)}</td>
                      )}
                      <td className="numeric">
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
        </section>

        <ChartPanel title="Today's activity" subtitle="The latest updates in the shop.">
          <ActivityList activity={today.activity} payments={today.payments} onOpenOrder={onOpenOrder} />
        </ChartPanel>
      </div>
    </>
  );
}

// --- activity -------------------------------------------------------------------------------------

type Entry = { key: string; at: string; orderId: string; icon: LucideIcon; tone: Tone; title: string; detail: string };

function describe(event: TodayActivity): Pick<Entry, "icon" | "tone" | "title"> {
  switch (event.event_type) {
    case "created":
      return { icon: Inbox, tone: "violet", title: event.employee_name ? "New order" : "New phone order" };
    case "accepted":
      return { icon: CheckCircle2, tone: "blue", title: "Phone order accepted" };
    case "cancelled":
      return { icon: XCircle, tone: "red", title: "Order cancelled" };
    default:
      if (event.to_status === "in_progress") return { icon: Printer, tone: "amber", title: "Work started" };
      if (event.to_status === "ready_for_pickup") return { icon: CheckCircle2, tone: "green", title: "Ready for pickup" };
      if (event.to_status === "collected") return { icon: PackageCheck, tone: "green", title: "Handed over" };
      return { icon: Clock, tone: "neutral", title: `Moved to ${event.to_status ? STATUS_LABELS[event.to_status] : "a new status"}` };
  }
}

function toEntries(activity: TodayActivity[], payments: TodayPayment[] | null): Entry[] {
  const fromEvents: Entry[] = activity.map((event, i) => ({
    key: `e${i}`,
    at: event.occurred_at,
    orderId: event.order_id,
    ...describe(event),
    detail: `${event.order_number} · ${event.employee_name ?? "from the customer's phone"}`,
  }));
  const fromPayments: Entry[] = (payments ?? []).map((payment, i) => ({
    key: `p${i}`,
    at: payment.occurred_at,
    orderId: payment.order_id,
    icon: CircleDollarSign,
    tone: "blue",
    title: `${formatPesewas(payment.applied_pesewas)} received`,
    detail: `${payment.order_number} · ${payment.method_label}`,
  }));
  // Newest first (ISO timestamps in UTC compare correctly as text).
  return [...fromEvents, ...fromPayments].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0)).slice(0, 8);
}

function ActivityList({
  activity,
  payments,
  onOpenOrder,
}: {
  activity: TodayActivity[];
  payments: TodayPayment[] | null;
  onOpenOrder: (orderId: string) => void;
}) {
  const list = toEntries(activity, payments);
  if (list.length === 0) return <Empty title="No activity today" text="Today's order updates will appear here." />;
  return (
    <ol className="activity">
      {list.map((entry) => (
        <li key={entry.key}>
          <button type="button" className="activity__item" onClick={() => onOpenOrder(entry.orderId)}>
            <span className={`activity__icon tone--${entry.tone}`} aria-hidden="true">
              <entry.icon size={16} />
            </span>
            <span className="activity__text">
              <span className="activity__title">{entry.title}</span>
              <span className="activity__detail">{entry.detail}</span>
            </span>
            <time className="activity__time" dateTime={entry.at}>
              {new Date(entry.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
            </time>
          </button>
        </li>
      ))}
    </ol>
  );
}

/**
 * V4 (Owner/Admin): prints made outside PrintFlow that nobody has explained
 * yet, and whether PrintFlow is watching. Nothing shows when all is well.
 */
function OutsidePrintsWarning({ warning, onOpen }: { warning: PrintWatchWarning; onOpen: (id: SectionId) => void }) {
  const lines: string[] = [];
  if (warning.unexplained > 0) {
    lines.push(
      `${warning.unexplained === 1 ? "1 print was" : `${warning.unexplained} prints were`} made outside PrintFlow and not explained` +
        (warning.unexplained_pesewas > 0 ? ` · about ${formatPesewas(warning.unexplained_pesewas)}` : ""),
    );
  }
  if (warning.problems_today > 0) {
    lines.push(`${warning.problems_today === 1 ? "1 time" : `${warning.problems_today} times`} today the print watch was stopped or interfered with`);
  }
  if (!warning.set_up) lines.push("Windows is not set up for the print watch yet");
  else if (!warning.watching) lines.push("PrintFlow is not watching prints right now");
  if (lines.length === 0) return null;
  return (
    <section className="printed-unpaid" aria-label="Prints outside PrintFlow">
      <TriangleAlert size={18} aria-hidden="true" className="printed-unpaid__icon" />
      <div>
        <p className="printed-unpaid__title">{lines[0]}</p>
        <ul className="printed-unpaid__list">
          {lines.slice(1).map((line) => (
            <li key={line} className="muted">{line}</li>
          ))}
          <li>
            <button type="button" className="inline-link" onClick={() => onOpen("print-watch")}>
              Open Outside prints
            </button>
          </li>
        </ul>
      </div>
    </section>
  );
}

/** A3 (Owner/Admin): staff money waiting for the admin's check, or not handed over yet. */
function MoneyCheckLine({ warning, onOpen }: { warning: MoneyCheckWarning; onOpen: (id: SectionId) => void }) {
  const lines: string[] = [];
  if (warning.awaiting_handovers > 0) {
    lines.push(
      `${warning.awaiting_handovers === 1 ? "1 hand-over is" : `${warning.awaiting_handovers} hand-overs are`} waiting for your check · ${formatPesewas(warning.awaiting_pesewas)}`,
    );
  }
  if (warning.people_holding > 0) {
    lines.push(
      `${warning.people_holding === 1 ? "1 person has" : `${warning.people_holding} people have`} money not handed over yet · ${formatPesewas(warning.held_pesewas)}`,
    );
  }
  if (lines.length === 0) return null;
  if (warning.oldest_at) lines.push(`The oldest is from ${formatDateTime(warning.oldest_at)}`);
  return (
    <section className="printed-unpaid" aria-label="Money check">
      <BanknoteCheck size={18} aria-hidden="true" className="printed-unpaid__icon" />
      <div>
        <p className="printed-unpaid__title">{lines[0]}</p>
        <ul className="printed-unpaid__list">
          {lines.slice(1).map((line) => (
            <li key={line} className="muted">{line}</li>
          ))}
          <li>
            <button type="button" className="inline-link" onClick={() => onOpen("money-check")}>
              Open Money check
            </button>
          </li>
        </ul>
      </div>
    </section>
  );
}

/** T4: printed work that has not been fully paid for (any day, until it is paid). */
function PrintedUnpaidWarning({ rows, onOpenOrder }: { rows: PrintedUnpaid[]; onOpenOrder: (orderId: string) => void }) {
  const owed = rows.reduce((sum, row) => sum + (row.balance_pesewas ?? 0), 0);
  const shown = rows.slice(0, 5);
  return (
    <section className="printed-unpaid" aria-label="Printed but not paid">
      <TriangleAlert size={18} aria-hidden="true" className="printed-unpaid__icon" />
      <div>
        <p className="printed-unpaid__title">
          {rows.length === 1 ? "1 order was printed but is not fully paid" : `${rows.length} orders were printed but are not fully paid`}
          {owed > 0 && <> · {formatPesewas(owed)} to collect</>}
        </p>
        <ul className="printed-unpaid__list">
          {shown.map((row) => (
            <li key={row.order_id}>
              <button type="button" className="inline-link" onClick={() => onOpenOrder(row.order_id)}>
                {row.order_number}
              </button>{" "}
              <span className="muted">
                {row.balance_pesewas === null ? "not priced yet" : `${formatPesewas(row.balance_pesewas)} due`}
              </span>
            </li>
          ))}
          {rows.length > shown.length && <li className="muted">and {rows.length - shown.length} more</li>}
        </ul>
      </div>
    </section>
  );
}
