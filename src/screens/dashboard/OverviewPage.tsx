import {
  ArrowRight,
  BarChart3,
  CalendarDays,
  CheckCircle2,
  CircleDollarSign,
  ClipboardList,
  Clock,
  Inbox,
  PackageCheck,
  Printer,
  RefreshCw,
  Wallet,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import type { Employee } from "../../api/auth";
import { getToday, type TodayActivity, type TodayOverview, type TodayPayment } from "../../api/dashboard";
import { STATUS_LABELS, type OrderStatus } from "../../api/orders";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import type { SectionId } from "../../dashboard/sections";
import { formatDate } from "../../utils/format";
import { formatPesewas } from "../../utils/money";
import { OrderBadges } from "./orders/OrderStatusBadge";

interface Props {
  employee: Employee;
  onOpen: (id: SectionId) => void;
  onOpenOrder: (orderId: string) => void;
}

/** The figures refresh on their own while the start page is open. */
const REFRESH_MS = 60_000;
const COUNT_UP_MS = 700;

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

  return (
    <>
      <div className="overview-bar">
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
      </div>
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
        {money && <RevenueChart blocks={today.revenue_blocks ?? []} hours={today.block_hours} />}
        <Distribution counts={counts} total={today.orders_today} />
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

        <section className="panel">
          <header className="panel__header panel__header--plain">
            <div>
              <h2>Today's activity</h2>
              <p className="muted">The latest updates in the shop.</p>
            </div>
          </header>
          <ActivityList activity={today.activity} payments={today.payments} onOpenOrder={onOpenOrder} />
        </section>
      </div>
    </>
  );
}

// --- stat cards ---------------------------------------------------------------------------------

type Tone = "blue" | "violet" | "amber" | "green" | "red" | "neutral";

function StatCard({
  icon: Icon,
  tone,
  label,
  value,
  caption,
  format = (n: number) => n.toLocaleString(),
}: {
  icon: LucideIcon;
  tone: Tone;
  label: string;
  value: number;
  caption: string;
  format?: (n: number) => string;
}) {
  const shown = useCountUp(value);
  return (
    <li className="stat-card">
      <span className={`stat-card__icon tone--${tone}`} aria-hidden="true">
        <Icon size={20} />
      </span>
      <span className="stat-card__label">{label}</span>
      <span className="stat-card__value" aria-label={format(value)}>
        {format(shown)}
      </span>
      <span className="stat-card__caption">{caption}</span>
    </li>
  );
}

/** Counts up to `target` in whole steps (display only; money stays in whole pesewas). */
function useCountUp(target: number): number {
  const [shown, setShown] = useState(target);
  const from = useRef(0);
  useEffect(() => {
    const start = from.current;
    from.current = target;
    if (start === target || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setShown(target);
      return;
    }
    const began = performance.now();
    let frame = 0;
    const step = (now: number) => {
      const progress = Math.min(1, (now - began) / COUNT_UP_MS);
      const eased = 1 - (1 - progress) ** 3;
      setShown(Math.round(start + (target - start) * eased));
      if (progress < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target]);
  return shown;
}

// --- revenue in four-hour blocks -----------------------------------------------------------------

const CHART_W = 560;
const CHART_H = 180;
const AXIS_W = 56;
const GRID_LINES = 4;

function RevenueChart({ blocks, hours }: { blocks: number[]; hours: number }) {
  const [active, setActive] = useState<number | null>(null);
  const peak = Math.max(...blocks, 0);
  const top = niceTop(peak);
  const plotW = CHART_W - AXIS_W;
  const slot = plotW / blocks.length;
  const barW = Math.min(44, slot * 0.56);
  const highlight = active ?? (peak > 0 ? blocks.indexOf(peak) : -1);
  const labels = blocks.map((_, i) => `${String(i * hours).padStart(2, "0")}:00`);
  return (
    <section className="panel">
      <header className="panel__header panel__header--plain">
        <div>
          <h2>Today's revenue</h2>
          <p className="muted">Money received, in {hours}-hour blocks.</p>
        </div>
        <span className="legend-chip">
          <span className="legend-chip__swatch" aria-hidden="true" /> Revenue
        </span>
      </header>
      <svg
        className="revenue-chart"
        viewBox={`0 0 ${CHART_W} ${CHART_H + 28}`}
        role="img"
        aria-label={`Today's revenue by ${hours}-hour block`}
        onMouseLeave={() => setActive(null)}
      >
        {Array.from({ length: GRID_LINES + 1 }, (_, n) => {
          const y = CHART_H - (n / GRID_LINES) * (CHART_H - 16);
          return (
            <g key={n} className="revenue-chart__grid">
              <line x1={AXIS_W} x2={CHART_W} y1={y} y2={y} />
              <text x={AXIS_W - 8} y={y + 4} textAnchor="end">
                {axisLabel((top / GRID_LINES) * n)}
              </text>
            </g>
          );
        })}
        {blocks.map((value, i) => {
          const height = top === 0 ? 0 : (value / top) * (CHART_H - 16);
          const x = AXIS_W + slot * i + (slot - barW) / 2;
          const y = CHART_H - Math.max(height, value > 0 ? 2 : 0);
          return (
            <g
              key={labels[i]}
              className={i === highlight ? "revenue-chart__bar revenue-chart__bar--active" : "revenue-chart__bar"}
              onMouseEnter={() => setActive(i)}
              onFocus={() => setActive(i)}
              onBlur={() => setActive(null)}
              tabIndex={0}
              aria-label={`${labels[i]}: ${formatPesewas(value)}`}
            >
              <rect className="revenue-chart__hit" x={AXIS_W + slot * i} y={0} width={slot} height={CHART_H} />
              <rect className="revenue-chart__fill" x={x} y={y} width={barW} height={CHART_H - y} rx={4} />
              {active === i && (
                <text className="revenue-chart__tip" x={x + barW / 2} y={Math.max(12, y - 8)} textAnchor="middle">
                  {formatPesewas(value)}
                </text>
              )}
              <text className="revenue-chart__label" x={AXIS_W + slot * i + slot / 2} y={CHART_H + 20} textAnchor="middle">
                {labels[i]}
              </text>
            </g>
          );
        })}
      </svg>
      <table className="visually-hidden">
        <caption>Today's revenue by block</caption>
        <tbody>
          {blocks.map((value, i) => (
            <tr key={labels[i]}>
              <th scope="row">{labels[i]}</th>
              <td>{formatPesewas(value)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

/** The smallest of 1, 2, 5 × 10^n whole cedis (in pesewas) at or above `peak`. */
function niceTop(peak: number): number {
  if (peak <= 0) return 0;
  let unit = 100;
  for (;;) {
    for (const factor of [1, 2, 5]) if (unit * factor >= peak) return unit * factor;
    unit *= 10;
  }
}

/**
 * Axis ticks in cedis: "0", "0.50", "1.50", "50", "1.5k". Ticks are a quarter
 * of a 1/2/5 × 100^n top, so they are whole pesewas; integer arithmetic only.
 */
function axisLabel(pesewas: number): string {
  const whole = Math.floor(pesewas / 100);
  const rest = pesewas % 100;
  if (whole >= 1000) return `${Math.floor(whole / 1000)}${whole % 1000 ? `.${Math.floor((whole % 1000) / 100)}` : ""}k`;
  return rest === 0 ? String(whole) : `${whole}.${String(rest).padStart(2, "0")}`;
}

// --- today's orders by status -----------------------------------------------------------------------

const DONUT_ORDER: OrderStatus[] = ["received", "in_progress", "ready_for_pickup", "collected", "cancelled"];
const RADIUS = 52;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
/** A small surface gap between segments (in circumference units). */
const GAP = 2;

function Distribution({ counts, total }: { counts: Partial<Record<OrderStatus, number>>; total: number }) {
  const entries = DONUT_ORDER.filter((status) => counts[status] !== undefined).map((status) => [status, counts[status] ?? 0] as const);
  const shown = entries.filter(([, count]) => count > 0);
  const gap = shown.length > 1 ? GAP : 0;
  const starts = shown.map((_, i) => shown.slice(0, i).reduce((sum, [, count]) => sum + (count / total) * CIRCUMFERENCE, 0));
  return (
    <section className="panel">
      <header className="panel__header panel__header--plain">
        <div>
          <h2>Today's orders by status</h2>
          <p className="muted">Where today's orders are now.</p>
        </div>
      </header>
      <div className="donut">
        <svg viewBox="0 0 140 140" className="donut__chart" role="img" aria-label={`${total} orders today`}>
          <circle className="donut__track" cx={70} cy={70} r={RADIUS} />
          {shown.map(([status, count], i) => (
            <circle
              key={status}
              className={`donut__segment status-stroke--${status}`}
              cx={70}
              cy={70}
              r={RADIUS}
              strokeDasharray={`${Math.max(0, (count / total) * CIRCUMFERENCE - gap)} ${CIRCUMFERENCE}`}
              strokeDashoffset={-starts[i]}
              transform="rotate(-90 70 70)"
            />
          ))}
          <text x={70} y={70} textAnchor="middle" className="donut__total">
            {total}
          </text>
          <text x={70} y={88} textAnchor="middle" className="donut__caption">
            orders today
          </text>
        </svg>
        <ul className="donut__legend">
          {entries.map(([status, count]) => (
            <li key={status}>
              <span className={`donut__swatch status-bg--${status}`} aria-hidden="true" />
              <span className="donut__name">{STATUS_LABELS[status]}</span>
              <span className="donut__count">{count}</span>
              <span className="donut__share">{total ? `${Math.round((count / total) * 100)}%` : "0%"}</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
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

function Empty({ title, text }: { title: string; text: string }) {
  return (
    <div className="empty">
      <Inbox size={22} aria-hidden="true" />
      <strong>{title}</strong>
      <span className="muted">{text}</span>
    </div>
  );
}
