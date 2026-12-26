import { Hourglass, Wallet } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { closeShift, getCurrentShift, startShift, type CashShift } from "../../../api/cashShifts";
import { getMyMoney, handOver, type Handover, type MyMoney } from "../../../api/money";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";

interface Props {
  explain: (error: unknown) => ErrorView;
  /** Bumped after a payment so the number of cash payments stays current. */
  refreshKey?: number;
  /** Called once a shift has started, closed or been handed over (e.g. to retry a cash payment). */
  onChanged?: (shift: CashShift | null) => void;
  /** Smaller, for inside the order's payment step. */
  compact?: boolean;
}

function plural(count: number, word: string): string {
  return count === 1 ? `1 ${word}` : `${count} ${word}s`;
}

/** What a hand-over held, without the cash amount (only the Owner/Admin counts it). */
function handedOverSummary(handover: Handover): string {
  const parts: string[] = [];
  if (handover.has_cash_shift) parts.push(`the cash in your drawer (${plural(handover.cash_payments, "cash payment")})`);
  if (handover.momo_pesewas > 0) parts.push(`${formatPesewas(handover.momo_pesewas)} Mobile Money`);
  if (handover.bank_pesewas > 0) parts.push(`${formatPesewas(handover.bank_pesewas)} bank transfers`);
  return parts.join(", ");
}

/**
 * T4 (owner's decision: per shift): the person taking cash counts the drawer
 * to start their shift.
 *
 * A2 (admin money check): staff do not count the drawer at the end. They
 * hand over their money and the Owner/Admin counts it, checks the Mobile
 * Money and bank payments, and accepts. Until that check they take no more
 * cash (MoMo and bank transfers still work). The Owner/Admin's own money is
 * checked when recorded, so they still count and close their own shift.
 */
export function CashShiftPanel({ explain, refreshKey = 0, onChanged, compact = false }: Props) {
  const [shift, setShift] = useState<CashShift | null | undefined>(undefined);
  const [money, setMoney] = useState<MyMoney | null>(null);
  const [amount, setAmount] = useState("");
  const [closing, setClosing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [closed, setClosed] = useState<CashShift | null>(null);
  const [handed, setHanded] = useState<Handover | null>(null);

  const load = useCallback(() => {
    Promise.all([getCurrentShift(), getMyMoney()]).then(
      ([current, mine]) => {
        setShift(current);
        setMoney(mine);
      },
      (caught: unknown) => {
        setShift(null);
        setMoney(null);
        setError(explain(caught));
      },
    );
  }, [explain]);

  useEffect(() => load(), [load, refreshKey]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (shift) {
        const result = await closeShift(shift.id, amount.trim());
        setClosed(result);
        setShift(null);
        setClosing(false);
        onChanged?.(null);
      } else {
        const started = await startShift(amount.trim());
        setClosed(null);
        setHanded(null);
        setShift(started);
        onChanged?.(started);
      }
      setAmount("");
      load();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  async function confirmHandOver() {
    setBusy(true);
    setError(null);
    try {
      const result = await handOver();
      setHanded(result);
      setConfirming(false);
      onChanged?.(null);
      load();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  if (shift === undefined) {
    return compact ? null : (
      <section className="panel cash-shift">
        <p className="muted" role="status">Loading your cash shift…</p>
      </section>
    );
  }

  const Wrapper = compact ? "div" : "section";
  const className = compact ? "cash-shift cash-shift--compact" : "panel cash-shift";
  const admin = money?.checks_own_money ?? false;
  // Staff: a handed-over cash shift stays open until the Owner/Admin's count closes it.
  const waitingCash = money !== null && !money.can_take_cash;
  const waiting = money?.waiting ?? [];
  const pending = money?.pending;
  const otherPayments = pending ? pending.payments.filter((payment) => payment.method !== "cash") : [];
  const canHandOver = !admin && pending !== undefined && (pending.has_cash_shift || otherPayments.length > 0);
  const difference = closed?.difference_pesewas ?? null;

  if (!admin && waitingCash) {
    const cashHandover = waiting.find((handover) => handover.has_cash_shift);
    return (
      <Wrapper className={className} aria-label="Cash shift">
        <div className="cash-shift__head">
          <Hourglass aria-hidden="true" size={18} />
          <h2 className="cash-shift__title">Your money is waiting for the admin's check</h2>
        </div>
        {handed && <Notice>Handed over. The admin will count the cash and check your Mobile Money payments.</Notice>}
        {cashHandover && (
          <p className="muted">
            Handed over {formatDateTime(cashHandover.handed_at)}: {handedOverSummary(cashHandover)}.
          </p>
        )}
        <p>
          You can still take Mobile Money and bank transfers. Cash, and a new shift, can start after the admin has
          checked.
        </p>
        {otherPayments.length > 0 && (
          <p className="muted">
            Since then: {plural(otherPayments.length, "Mobile Money or bank payment")}, to hand over next time.
          </p>
        )}
        <FormError error={error} />
      </Wrapper>
    );
  }

  return (
    <Wrapper className={className} aria-label="Cash shift">
      <div className="cash-shift__head">
        <Wallet aria-hidden="true" size={18} />
        <h2 className="cash-shift__title">{shift ? "Your cash shift is open" : "Cash shift"}</h2>
      </div>
      {closed && difference !== null && (
        <Notice>
          Shift closed. Expected {formatPesewas(closed.expected_pesewas)}, counted {formatPesewas(closed.counted_pesewas)}:{" "}
          {difference === 0
            ? "the drawer is exact."
            : difference < 0
              ? `${formatPesewas(-difference)} short.`
              : `${formatPesewas(difference)} over.`}
        </Notice>
      )}
      {handed && <Notice>Handed over. The admin will check your payments.</Notice>}
      {!admin && waiting.length > 0 && (
        <p className="muted">{plural(waiting.length, "hand-over")} waiting for the admin's check.</p>
      )}
      {shift ? (
        <p className="muted">
          Started {formatDateTime(shift.opened_at)} with {formatPesewas(shift.opening_float_pesewas)} in the drawer ·{" "}
          {plural(shift.cash_payments, "cash payment")}
        </p>
      ) : (
        <p className="muted">
          {admin
            ? "Before taking cash, count the cash in the drawer and start your shift. At the end, count it again and close it."
            : "Before taking cash, count the cash in the drawer and start your shift. At the end, hand over your money: the admin counts it."}
        </p>
      )}
      {!admin && !shift && otherPayments.length > 0 && (
        <p className="muted">
          You hold {plural(otherPayments.length, "Mobile Money or bank payment")} not handed over yet.
        </p>
      )}

      {admin && shift && !closing && (
        <div className="button-row">
          <button type="button" className="button button--secondary button--small" onClick={() => setClosing(true)}>
            Close shift…
          </button>
        </div>
      )}
      {canHandOver && !confirming && (
        <div className="button-row">
          <button type="button" className="button button--secondary button--small" onClick={() => setConfirming(true)}>
            Hand over my money…
          </button>
        </div>
      )}
      {canHandOver && confirming && (
        <div className="subpanel" role="group" aria-label="Hand over your money">
          <p>
            <strong>Hand over to the admin:</strong>{" "}
            {[
              pending?.has_cash_shift ? "all the cash in your drawer" : null,
              otherPayments.length > 0 ? plural(otherPayments.length, "Mobile Money or bank payment") : null,
            ]
              .filter(Boolean)
              .join(" and ")}
            .
          </p>
          <p className="muted">
            You do not count anything: the admin counts the cash and checks each Mobile Money payment.
            {pending?.has_cash_shift ? " After this you cannot take cash until the admin has checked." : ""}
          </p>
          <div className="button-row">
            <button type="button" className="button" disabled={busy} onClick={() => void confirmHandOver()}>
              {busy ? "Saving…" : "Hand over my money"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Not now
            </button>
          </div>
        </div>
      )}

      {(!shift || (admin && closing)) && (
        <form className="cash-shift__form" onSubmit={submit} noValidate>
          <div className="field field--short">
            <label htmlFor={compact ? "cash_shift_amount_step" : "cash_shift_amount"}>
              {shift ? "Cash counted in the drawer (GH₵)" : "Cash in the drawer now (GH₵)"}
            </label>
            <input
              id={compact ? "cash_shift_amount_step" : "cash_shift_amount"}
              inputMode="decimal"
              value={amount}
              disabled={busy}
              onChange={(event) => setAmount(event.target.value)}
              maxLength={12}
              autoComplete="off"
              placeholder="e.g. 50.00"
            />
            {shift && <p className="field__hint">Count every note and coin first.</p>}
          </div>
          <div className="button-row">
            <button type="submit" className="button" disabled={busy || !amount.trim()}>
              {busy ? "Saving…" : shift ? "Close shift" : "Start shift"}
            </button>
            {shift && (
              <button type="button" className="button button--secondary" disabled={busy} onClick={() => setClosing(false)}>
                Not now
              </button>
            )}
          </div>
        </form>
      )}
      <FormError error={error} />
    </Wrapper>
  );
}
