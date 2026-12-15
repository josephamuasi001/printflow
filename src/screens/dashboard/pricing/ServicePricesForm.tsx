import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";

import { setDraftServicePrices, type Draft, type ServicePrices, type ServiceRecord } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatPesewas } from "../../../utils/money";
import type { Explain } from "./PricingPage";
import { buildGrid, describeRate, gridToRates, newTier, type Grid } from "./rateGrid";

interface Props {
  service: ServiceRecord;
  /** This service's prices in the draft, if any. */
  saved: ServicePrices | undefined;
  explain: Explain;
  onSaved: (draft: Draft, removed: boolean) => void;
  onCancel: () => void;
}

const AMOUNT_PATTERN = /^\d{1,7}(\.\d{1,2})?$/;

/**
 * Enter one service's prices in the draft, in cedis (e.g. 0.70). An empty box
 * means the combination is not offered. Saving replaces all of this
 * service's prices in the draft; the backend checks every price again and
 * stores whole pesewas.
 */
export function ServicePricesForm({ service, saved, explain, onSaved, onCancel }: Props) {
  const [grid, setGrid] = useState<Grid>(() => buildGrid(service, saved));
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);

  const isArea = service.pricing_method === "area";
  const nothingToPrice = grid.sections.every((section) => section.rows.length === 0) && grid.tierGroups.length === 0;

  function setAmount(sectionIndex: number, rowIndex: number, amount: string) {
    setGrid((current) => ({
      ...current,
      sections: current.sections.map((section, s) =>
        s !== sectionIndex ? section : { ...section, rows: section.rows.map((row, r) => (r === rowIndex ? { ...row, amount } : row)) },
      ),
    }));
  }

  function setTier(groupIndex: number, tierId: number, change: Partial<{ min: string; max: string; amount: string }> | null) {
    setGrid((current) => ({
      ...current,
      tierGroups: current.tierGroups.map((group, g) =>
        g !== groupIndex
          ? group
          : {
              ...group,
              tiers: change === null ? group.tiers.filter((tier) => tier.id !== tierId) : group.tiers.map((tier) => (tier.id === tierId ? { ...tier, ...change } : tier)),
            },
      ),
    }));
  }

  function addTier(groupIndex: number) {
    setGrid((current) => ({
      ...current,
      tierGroups: current.tierGroups.map((group, g) => {
        if (g !== groupIndex) return group;
        // Suggest the next range start after the last one (display help only).
        const last = group.tiers[group.tiers.length - 1];
        const next = last && /^\d+$/.test(last.max.trim()) ? String(Number(last.max.trim()) + 1) : group.tiers.length === 0 ? "1" : "";
        return { ...group, tiers: [...group.tiers, newTier(next)] };
      }),
    }));
  }

  async function save(remove: boolean) {
    setError(null);
    const rates = remove ? [] : gridToRates(grid);
    if (typeof rates === "string") {
      setError({ message: rates, items: [] });
      return;
    }
    if (!remove) {
      const bad = rates.filter((rate) => !AMOUNT_PATTERN.test(rate.amount));
      if (bad.length > 0) {
        setError({
          message: "Enter prices in cedis with at most 2 decimal places, e.g. 0.70 or 12.",
          items: bad.slice(0, 5).map((rate) => `"${rate.amount}"`),
        });
        return;
      }
      if (rates.length === 0) {
        setError({ message: "Enter at least one price, or use Remove from draft.", items: [] });
        return;
      }
    }
    setBusy(true);
    try {
      const result = await setDraftServicePrices(service.id, {
        rates,
        minimum_charge: remove ? "0" : grid.minimumCharge.trim() || "0",
        minimum_area_m2: remove || !isArea ? null : grid.minimumArea.trim() || "0",
      });
      onSaved(result, remove);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void save(false);
  }

  return (
    <section className="panel">
      <h2>Prices: {service.name}</h2>
      <p className="muted">
        In cedis, e.g. 0.70. Leave a box empty for a combination the shop does not offer. Nothing changes for customers until
        the draft is published.
      </p>
      <FormError error={error} />
      {service.archived && (
        <p className="warning" role="status">
          This service is archived. Its prices can only be removed from the draft (or restore the service first).
        </p>
      )}
      {nothingToPrice && !service.archived && (
        <p className="warning" role="status">
          This service has no choices to price yet. Add them in the Services tab first.
        </p>
      )}
      {grid.isNew && !nothingToPrice && <p className="notice">This service has no prices in the draft yet.</p>}

      <form onSubmit={submit} noValidate>
        {grid.sections.map((section, sectionIndex) =>
          section.rows.length === 0 ? null : (
            <fieldset className="rate-section" key={section.component}>
              <legend>{section.title}</legend>
              {section.hint && <p className="field__hint">{section.hint}</p>}
              <div className="rate-grid">
                {section.rows.map((row, rowIndex) => {
                  const inputId = `rate_${section.component}_${rowIndex}`;
                  return (
                    <div className="rate-grid__row" key={row.key}>
                      <label htmlFor={inputId} className="rate-grid__label">
                        {row.label}
                      </label>
                      <span className="rate-grid__currency" aria-hidden="true">
                        GH₵
                      </span>
                      <input
                        id={inputId}
                        className="rate-grid__input"
                        inputMode="decimal"
                        value={row.amount}
                        onChange={(event) => setAmount(sectionIndex, rowIndex, event.target.value)}
                        maxLength={12}
                        autoComplete="off"
                        placeholder="not offered"
                        disabled={service.archived}
                        aria-describedby={`${inputId}_unit`}
                      />
                      <span className="rate-grid__unit muted" id={`${inputId}_unit`}>
                        {section.unit}
                      </span>
                    </div>
                  );
                })}
              </div>
            </fieldset>
          ),
        )}

        {grid.tierGroups.map((group, groupIndex) => (
          <fieldset className="rate-section" key={group.key}>
            <legend>Price per {service.unit_label}: {group.label}</legend>
            <p className="field__hint">By number of pages. Leave the last page count empty for "and more".</p>
            {group.tiers.length === 0 && <p className="muted">No page ranges: not offered.</p>}
            {group.tiers.map((tier, index) => {
              const prefix = `tier_${groupIndex}_${index}`;
              return (
                <div className="tier-row" key={tier.id}>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_min`}>From page</label>
                    <input id={`${prefix}_min`} inputMode="numeric" value={tier.min} maxLength={6} onChange={(event) => setTier(groupIndex, tier.id, { min: event.target.value })} disabled={service.archived} />
                  </div>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_max`}>To page</label>
                    <input id={`${prefix}_max`} inputMode="numeric" value={tier.max} maxLength={6} placeholder="and more" onChange={(event) => setTier(groupIndex, tier.id, { max: event.target.value })} disabled={service.archived} />
                  </div>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_amount`}>Price (GH₵)</label>
                    <input id={`${prefix}_amount`} inputMode="decimal" value={tier.amount} maxLength={12} onChange={(event) => setTier(groupIndex, tier.id, { amount: event.target.value })} disabled={service.archived} />
                  </div>
                  <button type="button" className="button button--secondary button--small" onClick={() => setTier(groupIndex, tier.id, null)} disabled={service.archived}>
                    Remove
                  </button>
                </div>
              );
            })}
            {!service.archived && (
              <button type="button" className="button button--secondary button--small button--icon" onClick={() => addTier(groupIndex)}>
                <Plus aria-hidden="true" size={14} />
                Add page range
              </button>
            )}
          </fieldset>
        ))}

        {!nothingToPrice && (
          <fieldset className="rate-section">
            <legend>Minimums</legend>
            <div className="rate-grid">
              <div className="rate-grid__row">
                <label htmlFor="minimum_charge" className="rate-grid__label">
                  Minimum charge
                </label>
                <span className="rate-grid__currency" aria-hidden="true">
                  GH₵
                </span>
                <input
                  id="minimum_charge"
                  className="rate-grid__input"
                  inputMode="decimal"
                  value={grid.minimumCharge}
                  onChange={(event) => setGrid({ ...grid, minimumCharge: event.target.value })}
                  maxLength={12}
                  disabled={service.archived}
                  aria-describedby="minimum_charge_hint"
                />
                <span className="rate-grid__unit muted" id="minimum_charge_hint">
                  per line (0 = none)
                </span>
              </div>
              {isArea && (
                <div className="rate-grid__row">
                  <label htmlFor="minimum_area" className="rate-grid__label">
                    Minimum billable area
                  </label>
                  <span className="rate-grid__currency" aria-hidden="true" />
                  <input
                    id="minimum_area"
                    className="rate-grid__input"
                    inputMode="decimal"
                    value={grid.minimumArea}
                    onChange={(event) => setGrid({ ...grid, minimumArea: event.target.value })}
                    maxLength={10}
                    disabled={service.archived}
                    aria-describedby="minimum_area_hint"
                  />
                  <span className="rate-grid__unit muted" id="minimum_area_hint">
                    m² per piece
                  </span>
                </div>
              )}
            </div>
          </fieldset>
        )}

        {grid.stale.length > 0 && (
          <div className="warning" role="status">
            <p className="warning__title">Prices for archived choices</p>
            <p>These prices in the draft are for choices or extras that are now archived. They will be removed when you save.</p>
            <ul>
              {grid.stale.map((rate, index) => (
                <li key={index}>
                  {describeRate(service, rate)}: {formatPesewas(rate.amount_pesewas)}
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="button-row">
          {!service.archived && !nothingToPrice && (
            <button type="submit" className="button" disabled={busy}>
              {busy ? "Saving…" : "Save prices in draft"}
            </button>
          )}
          {saved && (
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmRemove(true)}>
              Remove from draft
            </button>
          )}
          <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
        </div>
        {confirmRemove && (
          <div className="confirm" role="alertdialog" aria-labelledby="confirm-remove-prices">
            <p id="confirm-remove-prices">
              Remove all prices for <strong>{service.name}</strong> from the draft? Once published, it can no longer be priced
              on new work until it has prices again.
            </p>
            <div className="button-row">
              <button type="button" className="button button--danger" disabled={busy} onClick={() => void save(true)}>
                {busy ? "Removing…" : "Yes, remove"}
              </button>
              <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmRemove(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </form>
    </section>
  );
}
