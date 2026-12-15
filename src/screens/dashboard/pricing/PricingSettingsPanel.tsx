import { useEffect, useState, type FormEvent } from "react";

import { getPricingSettings, setCashierDiscountLimit, type PricingSettings } from "../../../api/pricing";
import { Field, FormError, Notice, type ErrorView } from "../../../components/Form";
import type { Explain } from "./PricingPage";

/** Owner/Admin: the largest discount a cashier may give without approval. */
export function PricingSettingsPanel({ explain }: { explain: Explain }) {
  const [settings, setSettings] = useState<PricingSettings | null>(null);
  const [percent, setPercent] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    getPricingSettings().then(
      (result) => {
        if (!active) return;
        setSettings(result);
        setPercent(result.cashier_discount_limit_percent);
      },
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [explain]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const result = await setCashierDiscountLimit(percent.trim());
      setSettings(result);
      setPercent(result.cashier_discount_limit_percent);
      setSaved(true);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Pricing settings</h2>
      {settings === null && !error && (
        <p className="muted" role="status">
          Loading settings…
        </p>
      )}
      {settings !== null && (
        <form onSubmit={(event) => void submit(event)} noValidate>
          <Field
            id="cashier_discount_limit"
            label="Cashier discount limit (%)"
            value={percent}
            onChange={(value) => {
              setPercent(value);
              setSaved(false);
            }}
            autoComplete="off"
            hint="A cashier may reduce an order by up to this share of its subtotal. Larger discounts need an Owner/Admin."
          />
          <FormError error={error} />
          {saved && <Notice>Saved. The limit is now {settings.cashier_discount_limit_percent} %.</Notice>}
          <div className="button-row">
            <button type="submit" className="button" disabled={busy || percent.trim() === settings.cashier_discount_limit_percent}>
              {busy ? "Saving…" : "Save"}
            </button>
          </div>
        </form>
      )}
      {settings === null && <FormError error={error} />}
    </section>
  );
}
