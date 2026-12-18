/**
 * Cards and charts shared by the daily overview and Reports & Analytics
 * (UI revamp U2/U3, from the Figma design).
 *
 * Charts are SVG whose sizes are attributes, never inline styles (the CSP
 * blocks style attributes). Colours come from classes in App.css. Every chart
 * has a legend or labels with the numbers, so colour is never the only cue,
 * and a hidden table for screen readers. Display only: the figures arrive
 * from the backend already added up, in whole pesewas.
 */

import { Inbox, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { STATUS_LABELS, type OrderStatus } from "../api/orders";
import { formatPesewas } from "../utils/money";

export type Tone = "blue" | "violet" | "amber" | "green" | "red" | "neutral";

const COUNT_UP_MS = 700;

// --- stat cards -------------------------------------------------------------------------------------

export function StatCard({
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

// --- panels ---------------------------------------------------------------------------------------------

export function ChartPanel({ title, subtitle, action, children }: { title: string; subtitle: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel">
      <header className="panel__header panel__header--plain">
        <div>
          <h2>{title}</h2>
          <p className="muted">{subtitle}</p>
        </div>
        {action}
      </header>
      {children}
    </section>
  );
}

export function Empty({ title, text }: { title: string; text: string }) {
  return (
    <div className="empty">
      <Inbox size={22} aria-hidden="true" />
      <strong>{title}</strong>
      <span className="muted">{text}</span>
    </div>
  );
}

// --- money bars -------------------------------------------------------------------------------------------

const CHART_W = 560;
const CHART_H = 180;
const AXIS_W = 56;
const GRID_LINES = 4;

export interface Bar {
  label: string;
  pesewas: number;
}

/** Money per time bucket. The highest bar (or the one under the pointer) is royal blue. */
export function MoneyBars({ title, subtitle, bars }: { title: string; subtitle: string; bars: Bar[] }) {
  const [active, setActive] = useState<number | null>(null);
  const values = bars.map((bar) => bar.pesewas);
  const peak = Math.max(...values, 0);
  const top = niceTop(peak);
  const slot = (CHART_W - AXIS_W) / Math.max(1, bars.length);
  const barW = Math.min(44, slot * 0.56);
  const highlight = active ?? (peak > 0 ? values.indexOf(peak) : -1);
  // Show every label when there is room, otherwise about eight of them.
  const labelEvery = Math.max(1, Math.ceil(bars.length / 8));
  const legend = (
    <span className="legend-chip">
      <span className="legend-chip__swatch" aria-hidden="true" /> Revenue
    </span>
  );
  return (
    <ChartPanel title={title} subtitle={subtitle} action={legend}>
      <svg className="revenue-chart" viewBox={`0 0 ${CHART_W} ${CHART_H + 28}`} role="img" aria-label={title} onMouseLeave={() => setActive(null)}>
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
        {bars.map((bar, i) => {
          const height = top === 0 ? 0 : (bar.pesewas / top) * (CHART_H - 16);
          const x = AXIS_W + slot * i + (slot - barW) / 2;
          const y = CHART_H - Math.max(height, bar.pesewas > 0 ? 2 : 0);
          return (
            <g
              key={`${bar.label}-${i}`}
              className={i === highlight ? "revenue-chart__bar revenue-chart__bar--active" : "revenue-chart__bar"}
              onMouseEnter={() => setActive(i)}
              onFocus={() => setActive(i)}
              onBlur={() => setActive(null)}
              tabIndex={0}
              aria-label={`${bar.label}: ${formatPesewas(bar.pesewas)}`}
            >
              <rect className="revenue-chart__hit" x={AXIS_W + slot * i} y={0} width={slot} height={CHART_H} />
              <rect className="revenue-chart__fill" x={x} y={y} width={barW} height={CHART_H - y} rx={Math.min(4, barW / 4)} />
              {active === i && (
                <text className="revenue-chart__tip" x={x + barW / 2} y={Math.max(12, y - 8)} textAnchor="middle">
                  {formatPesewas(bar.pesewas)}
                </text>
              )}
              {(i % labelEvery === 0 || active === i) && (
                <text className="revenue-chart__label" x={AXIS_W + slot * i + slot / 2} y={CHART_H + 20} textAnchor="middle">
                  {bar.label}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <table className="visually-hidden">
        <caption>{title}</caption>
        <tbody>
          {bars.map((bar, i) => (
            <tr key={`${bar.label}-${i}`}>
              <th scope="row">{bar.label}</th>
              <td>{formatPesewas(bar.pesewas)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </ChartPanel>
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

// --- donut ------------------------------------------------------------------------------------------------

export interface Slice {
  key: string;
  label: string;
  value: number;
  /** A colour from App.css, e.g. "status-received" or "series-1" (used as `…-stroke` and `…-bg`). */
  colour: string;
  /** Extra text in the legend, e.g. an amount. */
  note?: string;
}

const STATUS_ORDER: OrderStatus[] = ["received", "in_progress", "ready_for_pickup", "collected", "cancelled"];

/** Donut slices for the statuses present in `counts` (the backend leaves out those this employee may not see). */
export function statusSlices(counts: Partial<Record<OrderStatus, number>>): Slice[] {
  return STATUS_ORDER.filter((status) => counts[status] !== undefined).map((status) => ({
    key: status,
    label: STATUS_LABELS[status],
    value: counts[status] ?? 0,
    colour: `status-${status}`,
  }));
}

const RADIUS = 52;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
/** A small surface gap between segments (in circumference units). */
const GAP = 2;

export function Donut({ title, subtitle, slices, caption }: { title: string; subtitle: string; slices: Slice[]; caption: string }) {
  const total = slices.reduce((sum, slice) => sum + slice.value, 0);
  const shown = slices.filter((slice) => slice.value > 0);
  const gap = shown.length > 1 ? GAP : 0;
  const starts = shown.map((_, i) => shown.slice(0, i).reduce((sum, slice) => sum + (slice.value / total) * CIRCUMFERENCE, 0));
  return (
    <ChartPanel title={title} subtitle={subtitle}>
      <div className="donut">
        <svg viewBox="0 0 140 140" className="donut__chart" role="img" aria-label={`${total} ${caption}`}>
          <circle className="donut__track" cx={70} cy={70} r={RADIUS} />
          {shown.map((slice, i) => (
            <circle
              key={slice.key}
              className={`donut__segment ${slice.colour}-stroke`}
              cx={70}
              cy={70}
              r={RADIUS}
              strokeDasharray={`${Math.max(0, (slice.value / total) * CIRCUMFERENCE - gap)} ${CIRCUMFERENCE}`}
              strokeDashoffset={-starts[i]}
              transform="rotate(-90 70 70)"
            />
          ))}
          <text x={70} y={70} textAnchor="middle" className="donut__total">
            {total}
          </text>
          <text x={70} y={88} textAnchor="middle" className="donut__caption">
            {caption}
          </text>
        </svg>
        <ul className="donut__legend">
          {slices.map((slice) => (
            <li key={slice.key} className={slice.note ? "donut__row donut__row--note" : "donut__row"}>
              <span className={`donut__swatch ${slice.colour}-bg`} aria-hidden="true" />
              <span className="donut__name">
                {slice.label}
                {slice.note && <span className="donut__note">{slice.note}</span>}
              </span>
              <span className="donut__count">{slice.value}</span>
              <span className="donut__share">{total ? `${Math.round((slice.value / total) * 100)}%` : "0%"}</span>
            </li>
          ))}
        </ul>
      </div>
    </ChartPanel>
  );
}

// --- horizontal bars (counts) --------------------------------------------------------------------------------

export interface Meter {
  key: string;
  label: string;
  value: number;
  detail: string;
}

/** Counts as horizontal bars against the largest one (SVG widths, no inline styles). */
export function Meters({ title, subtitle, meters, empty }: { title: string; subtitle: string; meters: Meter[]; empty: ReactNode }) {
  const peak = Math.max(...meters.map((meter) => meter.value), 0);
  return (
    <ChartPanel title={title} subtitle={subtitle}>
      {meters.length === 0 ? (
        empty
      ) : (
        <ul className="meters">
          {meters.map((meter, i) => (
            <li key={meter.key}>
              <div className="meters__head">
                <span className="meters__label">{meter.label}</span>
                <span className="meters__detail">{meter.detail}</span>
              </div>
              <svg className="meters__bar" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
                <rect className="meters__track" x={0} y={0} width={100} height={10} rx={5} />
                <rect
                  className={i === 0 ? "meters__fill meters__fill--top" : "meters__fill"}
                  x={0}
                  y={0}
                  width={peak ? Math.max(2, (meter.value / peak) * 100) : 0}
                  height={10}
                  rx={5}
                />
              </svg>
            </li>
          ))}
        </ul>
      )}
    </ChartPanel>
  );
}
