import { useEffect, useState, type FormEvent } from "react";

import { getNumberCode, setNumberCode, type NumberCodeStatus } from "../../../api/orders";
import { FormError, Notice, type ErrorView } from "../../../components/Form";

interface Props {
  explain: (error: unknown) => ErrorView;
}

/**
 * Owner/Admin only (settings.manage): the four-letter shop code in order
 * numbers such as PF-2026-FAYA-000001. It can be changed only until the
 * year's first order exists; after that this panel hides itself. The
 * backend enforces the same rule.
 */
export function OrderNumberCodeSetup({ explain }: Props) {
  const [status, setStatus] = useState<NumberCodeStatus | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current = true;
    getNumberCode().then(
      (result) => {
        if (current) {
          setStatus(result);
          setCode(result.code);
        }
      },
      () => {
        // Not essential: without it, orders are still numbered with the saved code.
      },
    );
    return () => {
      current = false;
    };
  }, []);

  if (!status || status.locked) return null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await setNumberCode(code);
      setStatus(result);
      setCode(result.code);
      setMessage(`Saved. The first order of ${result.year} will be ${result.example}.`);
    } catch (caught) {
      setError(explain(caught));
    }
    setBusy(false);
  }

  return (
    <section className="panel">
      <h2>Order numbers for {status.year}</h2>
      <p>
        Orders will be numbered like <strong className="order-number">{status.example}</strong>. The four letters are the
        shop code. You can change it until the first order of {status.year} is created; after that it stays fixed for
        the year.
      </p>
      {message && <Notice>{message}</Notice>}
      <form className="inline-form" onSubmit={submit} noValidate>
        <div className="field">
          <label htmlFor="order_number_code">Shop code</label>
          <input
            id="order_number_code"
            value={code}
            onChange={(event) => setCode(event.target.value.toUpperCase())}
            maxLength={4}
            autoComplete="off"
            spellCheck={false}
            aria-describedby="order_number_code-hint"
          />
          <p className="field__hint" id="order_number_code-hint">
            Exactly 4 letters A-Z.
          </p>
        </div>
        <button type="submit" className="button" disabled={busy || code.trim().toUpperCase() === status.code}>
          {busy ? "Saving…" : "Save code"}
        </button>
      </form>
      <FormError error={error} />
    </section>
  );
}
