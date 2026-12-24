import { Wallet } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { closeShift, getCurrentShift, startShift, type CashShift } from "../../../api/cashShifts";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";

interface Props {
  explain: (error: unknown) => ErrorView;
  /** Bumped after a payment so the number of cash payments stays current. */
  refreshKey?: number;
  /** Called once a shift has started or closed (e.g. to retry a cash payment). */
  onChanged?: (shift: CashShift | null) => void;
  /** Smaller, for inside the order's payment step. */
  compact?: boolean;
}

/**
 * T4 (owner's decision: per shift): the person taking cash counts the drawer
 * to start their shift and counts it again to close. The count is blind:
 * how much cash should be there is shown after counting, with the
 * difference, which the owner sees in the staff report.
 */
export function CashShiftPanel({ explain, refreshKey = 0, onChanged, compact = false }: Props) {
  const [shift, setShift] = useState<CashShift | null | undefined>(undefined);
  const [amount, setAmount] = useState("");
  const [closing, setClosing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [closed, setClosed] = useState<CashShift | null>(null);

  const load = useCallback(() => {
    getCurrentShift().then(
      (current) => setShift(current),
      (caught: unknown) => {
        setShift(null);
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
        setShift(started);
        onChanged?.(started);
      }
      setAmount("");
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

  const difference = closed?.difference_pesewas ?? null;
  const Wrapper = compact ? "div" : "section";
  return (
    <Wrapper className={compact ? "cash-shift cash-shift--compact" : "panel cash-shift"} aria-label="Cash shift">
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
      {shift ? (
        <>
          <p className="muted">
            Started {formatDateTime(shift.opened_at)} with {formatPesewas(shift.opening_float_pesewas)} in the drawer ·{" "}
            {shift.cash_payments === 1 ? "1 cash payment" : `${shift.cash_payments} cash payments`}
          </p>
          {!closing && (
            <button type="button" className="button button--secondary button--small" onClick={() => setClosing(true)}>
              Close shift…
            </button>
          )}
        </>
      ) : (
        <p className="muted">
          Before taking cash, count the cash in the drawer and start your shift. At the end, count it again and close it.
        </p>
      )}
      {(!shift || closing) && (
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
            {shift && <p className="field__hint">Count every note and coin first. The difference is recorded for the owner.</p>}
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
