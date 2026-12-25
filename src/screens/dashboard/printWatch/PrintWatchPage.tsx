import { CalendarDays, CircleDollarSign, RefreshCw, ScanEye, ShieldCheck, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import {
  checkWatchNow,
  explainPrint,
  getWatchDay,
  getWatchSummary,
  REASON_LABELS,
  runWindowsSetup,
  type ExplanationReason,
  type OutsidePrint,
  type WatchColour,
  type WatchDay,
  type WatchEvent,
  type WatchStatus,
  type WatchSummary,
} from "../../../api/printWatch";
import { Empty, StatCard } from "../../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { PageActions } from "../../../dashboard/PageActions";
import { formatDate, formatDateTime, plural, todayIso } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";

interface Props {
  employee: Employee;
  refreshMe: () => Promise<void>;
}

const COLOUR_LABELS: Record<WatchColour, string> = {
  black_white: "Black & white",
  colour: "Colour",
  mixed: "Some pages colour",
  unknown: "Colour not known",
};

const EVENT_LABELS: Record<string, string> = {
  gap: "Not watching",
  windows_log_off: "Windows print log turned off",
  windows_log_cleared: "Windows print log cleared",
  keep_jobs_off: "“Keep printed documents” turned off",
  spooler_unreachable: "Windows print service not answering",
  setup_done: "Windows set up for the print watch",
};

const NOTE_MAX = 500;

/**
 * V4 (Owner/Admin): prints made on this PC without PrintFlow, day by day,
 * with what they would have cost; when nothing was watching; the one-time
 * Windows setup; and a once-only explanation for each print.
 */
export function PrintWatchPage({ employee, refreshMe }: Props) {
  const canExplain = employee.permissions.includes("print_watch.explain");
  const [day, setDay] = useState(todayIso());
  const [summary, setSummary] = useState<WatchSummary | null>(null);
  const [view, setView] = useState<WatchDay | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const [settingUp, setSettingUp] = useState(false);

  const explain = useCallback(
    (caught: unknown): ErrorView => {
      if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
      return describeError(caught);
    },
    [refreshMe],
  );

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    Promise.all([getWatchSummary(controller.signal), getWatchDay(day, controller.signal)])
      .then(([nextSummary, nextDay]) => {
        setSummary(nextSummary);
        setView(nextDay);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setError(explain(caught));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [day, explain, reload]);

  async function setUpWindows() {
    setSettingUp(true);
    setNotice(null);
    setError(null);
    try {
      const outcome = await runWindowsSetup();
      if (outcome === "declined") {
        setNotice("Windows' administrator prompt was refused, so nothing was changed.");
      } else {
        await checkWatchNow();
        setNotice(
          outcome === "done"
            ? "Windows is set up for the print watch."
            : "Windows was set up, but not everything could be changed. See “Windows set up for the print watch” in today's watch record.",
        );
      }
      setReload((n) => n + 1);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setSettingUp(false);
    }
  }

  function explained(updated: OutsidePrint) {
    setView((current) =>
      current && { ...current, prints: current.prints.map((item) => (item.id === updated.id ? updated : item)) },
    );
    setReload((n) => n + 1); // totals and the summary
  }

  return (
    <>
      <PageActions>
        <label className="date-chip date-chip--select">
          <CalendarDays size={17} aria-hidden="true" />
          <span className="visually-hidden">Day</span>
          <input type="date" value={day} max={todayIso()} onChange={(event) => event.target.value && setDay(event.target.value)} />
        </label>
        <button type="button" className="button button--secondary" onClick={() => setReload((n) => n + 1)} disabled={loading}>
          <RefreshCw size={16} aria-hidden="true" className={loading ? "spin" : undefined} />
          Refresh
        </button>
      </PageActions>
      <FormError error={error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}

      {summary && <StatusPanel status={summary.status} busy={settingUp} onSetUp={() => void setUpWindows()} />}

      {summary && (
        <ul className="stat-grid" aria-label="Outside prints in numbers">
          <StatCard icon={ScanEye} tone={summary.unexplained > 0 ? "amber" : "green"} label="Not explained" value={summary.unexplained} caption="Outside prints nobody has explained yet" />
          <StatCard
            icon={CircleDollarSign}
            tone={summary.unexplained_pesewas > 0 ? "amber" : "green"}
            label="Their estimated value"
            value={summary.unexplained_pesewas}
            format={formatPesewas}
            caption="At today's counter prices"
          />
          <StatCard
            icon={TriangleAlert}
            tone={summary.problems_7_days > 0 ? "red" : "green"}
            label="Not watching or interfered with"
            value={summary.problems_7_days}
            caption="Times in the last 7 days"
          />
        </ul>
      )}

      {summary && summary.days.length > 0 && (
        <section className="panel" aria-label="Recent days">
          <header className="panel__header panel__header--plain">
            <div>
              <h2>Recent days</h2>
              <p className="muted">Days in the last 60 with outside prints or problems. Choose one to see it.</p>
            </div>
          </header>
          <div className="button-row">
            {summary.days.map((item) => (
              <button
                key={item.day}
                type="button"
                className={`button button--small${item.day === day ? "" : " button--secondary"}`}
                aria-pressed={item.day === day}
                onClick={() => setDay(item.day)}
              >
                {formatDate(item.day)}
                {item.unexplained > 0 && <span className="badge badge--warn badge--small">{item.unexplained} to explain</span>}
                {item.problems > 0 && <span className="badge badge--error badge--small">{plural(item.problems, "problem")}</span>}
              </button>
            ))}
          </div>
        </section>
      )}

      {view && <DayPanel view={view} canExplain={canExplain} explain={explain} onExplained={explained} />}
      {!view && loading && <p className="muted" role="status">Loading outside prints…</p>}
    </>
  );
}

function StatusPanel({ status, busy, onSetUp }: { status: WatchStatus; busy: boolean; onSetUp: () => void }) {
  const setUp = status.set_up_at !== null;
  return (
    <section className={status.watching && setUp ? "notice" : "warning"} aria-label="Print watch status">
      <p>
        {status.watching ? (
          <>
            <ShieldCheck size={16} aria-hidden="true" /> <strong>PrintFlow is watching every print on this PC.</strong>
          </>
        ) : (
          <>
            <TriangleAlert size={16} aria-hidden="true" /> <strong>PrintFlow is not watching prints right now.</strong>{" "}
            {status.last_seen_at ? `It last watched at ${formatDateTime(status.last_seen_at)}.` : "It has not watched on this PC yet."}
          </>
        )}
      </p>
      {setUp ? (
        <p className="muted">
          Windows was set up on {formatDateTime(status.set_up_at)}
          {status.windows_log_on === false && " · the Windows print log is OFF now"}
          {status.kept_printers.length > 0 && ` · keeping printed documents on ${status.kept_printers.join(", ")}`}.
        </p>
      ) : (
        <p>
          Windows is not set up yet. A one-time setup turns on Windows' own print log (so prints made while PrintFlow is closed are
          caught up), writes real document names into it, and makes this PC's printers keep printed documents long enough for
          PrintFlow to read their colour. Windows will ask for an administrator's approval.
        </p>
      )}
      <div className="button-row">
        <button type="button" className={setUp ? "button button--secondary button--small" : "button button--small"} onClick={onSetUp} disabled={busy}>
          {busy ? "Waiting for Windows…" : setUp ? "Run the Windows setup again" : "Set up Windows"}
        </button>
      </div>
    </section>
  );
}

function DayPanel({
  view,
  canExplain,
  explain,
  onExplained,
}: {
  view: WatchDay;
  canExplain: boolean;
  explain: (error: unknown) => ErrorView;
  onExplained: (updated: OutsidePrint) => void;
}) {
  const [explaining, setExplaining] = useState<string | null>(null);
  const totals = view.totals;
  return (
    <section className="panel panel--flush" aria-label={`Outside prints on ${formatDate(view.day)}`}>
      <header className="panel__header">
        <div>
          <h2>{formatDate(view.day)}</h2>
          <p className="muted">
            {plural(totals.outside, "outside print")} · {plural(totals.pages, "page")} · about {formatPesewas(totals.estimate_pesewas)}
            {totals.not_priced > 0 && ` (${totals.not_priced} could not be priced)`}
            {totals.unexplained > 0 && ` · ${totals.unexplained} not explained (${formatPesewas(totals.unexplained_pesewas)})`}
            {totals.cancelled > 0 && ` · ${totals.cancelled} cancelled`} · {plural(totals.printflow, "print")} from PrintFlow
          </p>
        </div>
      </header>

      {view.events.length > 0 && <EventList events={view.events} />}

      {view.prints.length === 0 ? (
        <Empty title="No outside prints" text="Nothing was printed on this PC without PrintFlow on this day." />
      ) : (
        <div className="table-wrap">
          <table className="table table--compact watch-table">
            <thead>
              <tr>
                <th scope="col">Time</th>
                <th scope="col">File and printer</th>
                <th scope="col" className="table__amount">Pages</th>
                <th scope="col" className="watch-table__colour">Colour & paper</th>
                <th scope="col" title="Who had PrintFlow open at that moment">Signed in</th>
                <th scope="col" className="table__amount">Estimate</th>
                <th scope="col">Explanation</th>
              </tr>
            </thead>
            <tbody>
              {view.prints.map((item) => (
                <PrintRows
                  key={item.id}
                  item={item}
                  open={explaining === item.id}
                  canExplain={canExplain}
                  onOpen={() => setExplaining(item.id)}
                  onClose={() => setExplaining(null)}
                  explain={explain}
                  onExplained={(updated) => {
                    setExplaining(null);
                    onExplained(updated);
                  }}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted panel-filters">
        Estimates use the current price list. A print read from Windows' own log has no colour or paper, so it is priced as colour
        on A4. “Signed in” is whoever had PrintFlow open at that moment; it is not proof they printed.
      </p>
    </section>
  );
}

function EventList({ events }: { events: WatchEvent[] }) {
  return (
    <ul className="watch-events" aria-label="The watch's own record">
      {events.map((event) => (
        <li key={event.id}>
          {event.problem ? <span className="badge badge--error badge--small">Problem</span> : <span className="badge badge--info badge--small">Note</span>}{" "}
          <strong>{EVENT_LABELS[event.kind] ?? event.kind}</strong>
          {event.printer_name && <> · {event.printer_name}</>} ·{" "}
          {event.kind === "gap" && event.started_at && event.ended_at
            ? `${formatDateTime(event.started_at)} – ${formatDateTime(event.ended_at)}`
            : formatDateTime(event.at)}
          {event.detail && <span className="muted"> {event.detail}</span>}
        </li>
      ))}
    </ul>
  );
}

function formatTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleTimeString(undefined, { timeStyle: "short" });
}

function copiesText(item: OutsidePrint): string | null {
  return item.copies && item.copies > 1 && item.pages !== null ? `${item.pages} × ${item.copies} copies` : null;
}

function PrintRows({
  item,
  open,
  canExplain,
  onOpen,
  onClose,
  explain,
  onExplained,
}: {
  item: OutsidePrint;
  open: boolean;
  canExplain: boolean;
  onOpen: () => void;
  onClose: () => void;
  explain: (error: unknown) => ErrorView;
  onExplained: (updated: OutsidePrint) => void;
}) {
  const cancelled = item.outcome === "cancelled";
  const colour =
    item.colour === "mixed" && item.colour_pages !== null
      ? `${plural(item.colour_pages, "page")} in colour`
      : COLOUR_LABELS[item.colour];
  const paper = [item.paper, item.sides === "double" ? "both sides" : item.sides === "single" ? "one side" : null].filter(Boolean).join(", ");
  return (
    <>
      <tr>
        <th scope="row">
          {formatTime(item.printed_at)}
          {item.source === "windows_log" && <span className="muted">from the Windows log</span>}
        </th>
        <td className="watch-table__file">
          {item.document_name ?? "No name"}
          <span className="muted">{item.printer_name}</span>
          {item.windows_user && (
            <span className="muted">
              Windows user {item.windows_user}
              {item.machine ? ` on ${item.machine.replace(/^\\\\/, "")}` : ""}
            </span>
          )}
        </td>
        <td className="table__amount">
          {item.total_pages ?? "—"}
          {copiesText(item) && <span className="muted">{copiesText(item)}</span>}
        </td>
        <td className="watch-table__colour">
          {colour}
          {paper && <span className="muted">{paper}</span>}
        </td>
        <td>{item.signed_in?.full_name ?? <span className="muted">Nobody</span>}</td>
        <td className="table__amount">
          {cancelled ? <span className="badge badge--info badge--small">Cancelled</span> : formatPesewas(item.estimate_pesewas)}
          {item.estimate_note && <span className="muted">{item.estimate_note}</span>}
        </td>
        <td>
          {item.explanation ? (
            <>
              {item.explanation.reason_label}
              {item.explanation.order_number && <> · {item.explanation.order_number}</>}
              <span className="muted">
                {item.explanation.note ? `“${item.explanation.note}” · ` : ""}
                {item.explanation.explained_by.full_name}, {formatDateTime(item.explanation.explained_at)}
              </span>
            </>
          ) : open ? (
            <span className="muted">Below</span>
          ) : canExplain ? (
            <button type="button" className="button button--secondary button--small" onClick={onOpen}>
              Explain
            </button>
          ) : cancelled ? (
            <span className="muted">—</span>
          ) : (
            <span className="badge badge--warn badge--small">Not explained</span>
          )}
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} className="watch-table__form">
            <ExplainForm item={item} onCancel={onClose} explain={explain} onExplained={onExplained} />
          </td>
        </tr>
      )}
    </>
  );
}

function ExplainForm({
  item,
  onCancel,
  explain,
  onExplained,
}: {
  item: OutsidePrint;
  onCancel: () => void;
  explain: (error: unknown) => ErrorView;
  onExplained: (updated: OutsidePrint) => void;
}) {
  const [reason, setReason] = useState<ExplanationReason>("shop_use");
  const [orderNumber, setOrderNumber] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const id = `explain-${item.id}`;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onExplained(
        await explainPrint(item.id, {
          reason,
          order_number: reason === "order" ? orderNumber.trim() : undefined,
          note: note.trim() || undefined,
        }),
      );
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <form className="confirm confirm--neutral" aria-labelledby={`${id}-title`} onSubmit={(event) => void submit(event)} noValidate>
      <p id={`${id}-title`}>
        What was <strong>{item.document_name ?? "this print"}</strong>? An explanation is kept for good and cannot be changed later.
      </p>
      <div className="watch-explain">
        <div className="field">
          <label htmlFor={`${id}-reason`}>It was</label>
          <select id={`${id}-reason`} value={reason} onChange={(event) => setReason(event.target.value as ExplanationReason)}>
            {(Object.keys(REASON_LABELS) as ExplanationReason[]).map((value) => (
              <option key={value} value={value}>
                {REASON_LABELS[value]}
              </option>
            ))}
          </select>
        </div>
        {reason === "order" && (
          <div className="field">
            <label htmlFor={`${id}-order`}>Order number</label>
            <input id={`${id}-order`} value={orderNumber} maxLength={40} placeholder="As on the receipt" onChange={(event) => setOrderNumber(event.target.value)} required />
          </div>
        )}
        <div className="field">
          <label htmlFor={`${id}-note`}>Note{reason === "other" ? "" : " (optional)"}</label>
          <input id={`${id}-note`} value={note} maxLength={NOTE_MAX} onChange={(event) => setNote(event.target.value)} required={reason === "other"} />
        </div>
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Saving…" : "Save explanation"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
