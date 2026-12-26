import { BanknoteCheck, CalendarDays, Clock, HandCoins, RefreshCw, ScanEye } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import {
  checkHandover,
  getMoneyDay,
  getMoneyOverview,
  handOverFor,
  type Handover,
  type MoneyDay,
  type MoneyOverview,
  type MoneyPayment,
  type PersonPending,
} from "../../../api/money";
import { getWatchDay, type DayTotals } from "../../../api/printWatch";
import { Empty, StatCard } from "../../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { PageActions } from "../../../dashboard/PageActions";
import { formatDate, formatDateTime, plural, todayIso } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";

interface Props {
  employee: Employee;
  refreshMe: () => Promise<void>;
}

const NOTE_MAX = 500;

const METHOD_LABELS: Record<MoneyPayment["method"], string> = {
  cash: "Cash",
  mobile_money: "Mobile Money",
  bank_transfer: "Bank transfer",
};

function signed(pesewas: number): string {
  if (pesewas === 0) return "exact";
  return pesewas < 0 ? `${formatPesewas(-pesewas)} short` : `${formatPesewas(pesewas)} over`;
}

/** What the admin found, in one line. */
function resultLine(handover: Handover): string {
  const check = handover.check;
  if (!check) return "";
  const parts: string[] = [];
  if (check.counted_cash_pesewas !== null && check.cash_difference_pesewas !== null) {
    parts.push(`counted ${formatPesewas(check.counted_cash_pesewas)}: ${signed(check.cash_difference_pesewas)}`);
  }
  if (check.missing_pesewas > 0) parts.push(`${formatPesewas(check.missing_pesewas)} MoMo / bank not found`);
  else if (handover.momo_pesewas + handover.bank_pesewas > 0) parts.push("all MoMo / bank found");
  return parts.join(" · ");
}

/**
 * A3 (Owner/Admin): the admin money check. Staff hand over their money
 * without counting it; here the admin counts the cash, ticks each Mobile
 * Money / bank payment off against the shop's statement, and accepts. A day
 * is accepted when every payment of it is checked.
 */
export function MoneyCheckPage({ employee, refreshMe }: Props) {
  const seesOutsidePrints = employee.permissions.includes("print_watch.view");
  const [day, setDay] = useState(todayIso());
  const [overview, setOverview] = useState<MoneyOverview | null>(null);
  const [view, setView] = useState<MoneyDay | null>(null);
  const [outside, setOutside] = useState<DayTotals | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const [checking, setChecking] = useState<string | null>(null);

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
    Promise.all([
      getMoneyOverview(controller.signal),
      getMoneyDay(day, controller.signal),
      seesOutsidePrints ? getWatchDay(day, controller.signal).then((watch) => watch.totals).catch(() => null) : Promise.resolve(null),
    ])
      .then(([nextOverview, nextDay, nextOutside]) => {
        setOverview(nextOverview);
        setView(nextDay);
        setOutside(nextOutside);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setError(explain(caught));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [day, explain, reload, seesOutsidePrints]);

  function checked(handover: Handover) {
    setChecking(null);
    setNotice(`Accepted ${handover.employee.full_name ? `${handover.employee.full_name}'s` : "the"} money: ${resultLine(handover) || "checked"}.`);
    setReload((n) => n + 1);
  }

  function handedOver(handover: Handover) {
    setNotice(`${handover.employee.full_name ? `${handover.employee.full_name}'s` : "Their"} money is handed over. Check it below.`);
    setReload((n) => n + 1);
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

      {overview && (
        <ul className="stat-grid" aria-label="Money check in numbers">
          <StatCard
            icon={BanknoteCheck}
            tone={overview.awaiting_check.length > 0 ? "amber" : "green"}
            label="Waiting for your check"
            value={overview.awaiting_pesewas}
            format={formatPesewas}
            caption={plural(overview.awaiting_check.length, "hand-over")}
          />
          <StatCard
            icon={HandCoins}
            tone={overview.not_handed_over.length > 0 ? "amber" : "green"}
            label="Still with staff"
            value={overview.not_handed_over_pesewas}
            format={formatPesewas}
            caption={overview.not_handed_over.length === 0 ? "Nobody holds money now" : `${plural(overview.not_handed_over.length, "person")} not handed over`}
          />
        </ul>
      )}

      {overview && (
        <section className="panel" aria-label="Waiting for your check">
          <header className="panel__header panel__header--plain">
            <div>
              <h2>Waiting for your check</h2>
              <p className="muted">Count the cash, find each Mobile Money and bank payment in the shop's statement, then accept.</p>
            </div>
          </header>
          {overview.awaiting_check.length === 0 ? (
            <Empty title="Nothing to check" text="Money staff hand over appears here." />
          ) : (
            <ul className="money-list">
              {overview.awaiting_check.map((handover) => (
                <li key={handover.id} className="money-card">
                  <HandoverSummary handover={handover} />
                  {checking === handover.id ? (
                    <CheckForm handover={handover} explain={explain} onCancel={() => setChecking(null)} onChecked={checked} />
                  ) : (
                    <div className="button-row">
                      <button type="button" className="button button--small" onClick={() => setChecking(handover.id)}>
                        Check and accept…
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {overview && overview.not_handed_over.length > 0 && (
        <section className="panel" aria-label="Still with staff">
          <header className="panel__header panel__header--plain">
            <div>
              <h2>Still with staff</h2>
              <p className="muted">
                Money staff have taken and not handed over yet. If someone left without handing over, hand it over for them, then
                check it.
              </p>
            </div>
          </header>
          <ul className="money-list">
            {overview.not_handed_over.map((person) => (
              <HolderRow key={person.employee.id} person={person} explain={explain} onHandedOver={handedOver} />
            ))}
          </ul>
        </section>
      )}

      {view && <DayPanel view={view} outside={outside} />}
      {!view && loading && <p className="muted" role="status">Loading the money check…</p>}
    </>
  );
}

function HandoverSummary({ handover }: { handover: Handover }) {
  const someoneElse = handover.handed_by.id !== handover.employee.id;
  return (
    <div className="money-card__head">
      <div>
        <p className="money-card__title">{handover.employee.full_name ?? "Someone"}</p>
        <p className="muted">
          Handed over {formatDateTime(handover.handed_at)}
          {someoneElse && ` by ${handover.handed_by.full_name ?? "the admin"}`}
        </p>
      </div>
      <dl className="money-card__sums">
        {handover.has_cash_shift && (
          <div>
            <dt>Cash expected in the drawer</dt>
            <dd>
              <strong>{formatPesewas(handover.expected_cash_pesewas)}</strong>
              <span className="muted">
                {" "}
                ({formatPesewas(handover.opening_float_pesewas)} float + {formatPesewas(handover.cash_pesewas)} from{" "}
                {plural(handover.cash_payments, "cash payment")})
              </span>
            </dd>
          </div>
        )}
        {handover.momo_pesewas > 0 && (
          <div>
            <dt>Mobile Money</dt>
            <dd>{formatPesewas(handover.momo_pesewas)}</dd>
          </div>
        )}
        {handover.bank_pesewas > 0 && (
          <div>
            <dt>Bank transfers</dt>
            <dd>{formatPesewas(handover.bank_pesewas)}</dd>
          </div>
        )}
      </dl>
    </div>
  );
}

function CheckForm({
  handover,
  explain,
  onCancel,
  onChecked,
}: {
  handover: Handover;
  explain: (error: unknown) => ErrorView;
  onCancel: () => void;
  onChecked: (handover: Handover) => void;
}) {
  const others = handover.payments.filter((payment) => payment.method !== "cash");
  const [counted, setCounted] = useState("");
  const [found, setFound] = useState<Record<string, boolean>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const id = `check-${handover.id}`;
  const allTicked = others.every((payment) => payment.id in found);
  const anyMissing = others.some((payment) => found[payment.id] === false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onChecked(
        await checkHandover(handover.id, {
          countedCash: handover.has_cash_shift ? counted : undefined,
          found,
          note,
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
        <strong>Check {handover.employee.full_name ?? "this"}'s money.</strong> Your check is kept for good and cannot be changed
        later.
      </p>
      {handover.has_cash_shift && (
        <div className="field field--short">
          <label htmlFor={`${id}-counted`}>Cash you counted in the drawer (GH₵)</label>
          <input
            id={`${id}-counted`}
            inputMode="decimal"
            value={counted}
            disabled={busy}
            maxLength={12}
            autoComplete="off"
            placeholder="e.g. 70.00"
            onChange={(event) => setCounted(event.target.value)}
          />
          <p className="field__hint">Count every note and coin, including the float.</p>
        </div>
      )}
      {others.length > 0 && (
        <fieldset className="money-found">
          <legend>Find each one in the shop's MoMo or bank statement</legend>
          <ul className="money-found__list">
            {others.map((payment) => (
              <li key={payment.id}>
                <span className="money-found__what">
                  <strong>{formatPesewas(payment.applied_pesewas)}</strong> {METHOD_LABELS[payment.method]}
                  {payment.transaction_id && <> · {payment.transaction_id}</>}
                  <span className="muted">
                    {payment.order_number} · {formatDateTime(payment.recorded_at)}
                  </span>
                </span>
                <span className="money-found__choice">
                  <label>
                    <input
                      type="radio"
                      name={`${id}-${payment.id}`}
                      checked={found[payment.id] === true}
                      disabled={busy}
                      onChange={() => setFound((current) => ({ ...current, [payment.id]: true }))}
                    />{" "}
                    Found
                  </label>
                  <label>
                    <input
                      type="radio"
                      name={`${id}-${payment.id}`}
                      checked={found[payment.id] === false}
                      disabled={busy}
                      onChange={() => setFound((current) => ({ ...current, [payment.id]: false }))}
                    />{" "}
                    Not found
                  </label>
                </span>
              </li>
            ))}
          </ul>
        </fieldset>
      )}
      <div className="field">
        <label htmlFor={`${id}-note`}>Note {anyMissing ? "" : "(needed if the money does not tally)"}</label>
        <input id={`${id}-note`} value={note} maxLength={NOTE_MAX} disabled={busy} onChange={(event) => setNote(event.target.value)} />
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy || !allTicked || (handover.has_cash_shift && !counted.trim())}>
          {busy ? "Saving…" : "Accept"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function HolderRow({
  person,
  explain,
  onHandedOver,
}: {
  person: PersonPending;
  explain: (error: unknown) => ErrorView;
  onHandedOver: (handover: Handover) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const pending = person.pending;
  const name = person.employee.full_name ?? "This person";

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onHandedOver(await handOverFor(person.employee.id));
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <li className="money-card">
      <div className="money-card__head">
        <div>
          <p className="money-card__title">{name}</p>
          {pending.oldest_at && (
            <p className="muted">
              <Clock size={14} aria-hidden="true" /> Since {formatDateTime(pending.oldest_at)}
            </p>
          )}
        </div>
        <dl className="money-card__sums">
          {pending.has_cash_shift && (
            <div>
              <dt>Cash shift open</dt>
              <dd>
                {formatPesewas(pending.expected_cash_pesewas)} expected
                <span className="muted"> ({plural(pending.cash_payments, "cash payment")})</span>
              </dd>
            </div>
          )}
          {pending.momo_pesewas > 0 && (
            <div>
              <dt>Mobile Money</dt>
              <dd>{formatPesewas(pending.momo_pesewas)}</dd>
            </div>
          )}
          {pending.bank_pesewas > 0 && (
            <div>
              <dt>Bank transfers</dt>
              <dd>{formatPesewas(pending.bank_pesewas)}</dd>
            </div>
          )}
        </dl>
      </div>
      {confirming ? (
        <div className="confirm confirm--neutral">
          <p>
            Hand over {name}'s money for them? Do this when they have left without handing over. You then check it as usual.
          </p>
          <FormError error={error} />
          <div className="button-row">
            <button type="button" className="button" disabled={busy} onClick={() => void confirm()}>
              {busy ? "Saving…" : "Hand over for them"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="button-row">
          <button type="button" className="button button--secondary button--small" onClick={() => setConfirming(true)}>
            Hand over for them…
          </button>
        </div>
      )}
    </li>
  );
}

function DayPanel({ view, outside }: { view: MoneyDay; outside: DayTotals | null }) {
  const status =
    view.payments === 0 ? (
      <span className="badge badge--info">No payments</span>
    ) : view.accepted ? (
      <span className="badge badge--ok">Day accepted{view.accepted_at ? ` · ${formatDateTime(view.accepted_at)}` : ""}</span>
    ) : (
      <span className="badge badge--warn">Not accepted yet</span>
    );
  return (
    <section className="panel panel--flush" aria-label={`Money on ${formatDate(view.day)}`}>
      <header className="panel__header">
        <div>
          <h2>{formatDate(view.day)}</h2>
          <p className="muted">{plural(view.payments, "payment")} recorded this day</p>
        </div>
        {status}
      </header>

      {view.people.length === 0 ? (
        <Empty title="No money this day" text="Nobody recorded a payment on this day." />
      ) : (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">Person</th>
                <th scope="col" className="table__amount">Checked</th>
                <th scope="col" className="table__amount">Awaiting check</th>
                <th scope="col" className="table__amount">Not handed over</th>
                <th scope="col" className="table__amount">Not found</th>
                <th scope="col" className="table__amount" title="From your checks made this day">Cash difference</th>
              </tr>
            </thead>
            <tbody>
              {view.people.map((person) => (
                <tr key={person.employee.id}>
                  <th scope="row">
                    {person.employee.full_name}
                    <span className="muted payment-history__line">{plural(person.payments, "payment")}</span>
                  </th>
                  <td className="table__amount">{formatPesewas(person.checked_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(person.awaiting_check_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(person.not_handed_over_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(person.not_found_pesewas)}</td>
                  <td className="table__amount">
                    {person.cash_difference_pesewas === 0 ? "—" : signed(person.cash_difference_pesewas)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {view.handovers.length > 0 && (
        <div className="panel__body">
          <h3>Hand-overs</h3>
          <ul className="money-history">
            {view.handovers.map((handover) => (
              <li key={handover.id}>
                <strong>{handover.employee.full_name}</strong> · handed over {formatDateTime(handover.handed_at)}
                {handover.handed_by.id !== handover.employee.id && ` by ${handover.handed_by.full_name ?? "the admin"}`} ·{" "}
                {handover.check ? (
                  <>
                    <span className={handover.check.shortfall_pesewas > 0 ? "badge badge--error badge--small" : "badge badge--ok badge--small"}>
                      {handover.check.shortfall_pesewas > 0 ? `${formatPesewas(handover.check.shortfall_pesewas)} short` : "Tallies"}
                    </span>{" "}
                    {resultLine(handover)}
                    <span className="muted payment-history__line">
                      Checked by {handover.check.checked_by.full_name}, {formatDateTime(handover.check.checked_at)}
                      {handover.check.note && ` · “${handover.check.note}”`}
                    </span>
                  </>
                ) : (
                  <span className="badge badge--warn badge--small">Waiting for your check</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {outside && outside.outside > 0 && (
        <p className="muted panel-filters">
          <ScanEye size={14} aria-hidden="true" /> For your information: {plural(outside.outside, "print")} made outside PrintFlow this
          day
          {outside.unexplained > 0
            ? `, ${outside.unexplained} not explained (about ${formatPesewas(outside.unexplained_pesewas)}). See Outside prints.`
            : ", all explained."}
        </p>
      )}
    </section>
  );
}
