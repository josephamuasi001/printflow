import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";

import { setDraftServiceCosts, type CostDraft } from "../../../api/costs";
import type { ServicePrices, ServiceRecord } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import type { Explain } from "./PricingPage";
import { buildGrid, gridToRates, newTier, type Grid } from "./rateGrid";

interface Props {
  service: ServiceRecord;
  saved: ServicePrices | undefined;
  explain: Explain;
  onSaved: (draft: CostDraft, removed: boolean) => void;
  onCancel: () => void;
}

const AMOUNT_PATTERN = /^\d{1,7}(\.\d{1,2})?$/;

function costGrid(service: ServiceRecord, saved: ServicePrices | undefined): Grid {
  const grid = buildGrid(service, saved);
  return { ...grid, minimumArea: saved?.minimum_area_m2 ?? "0" };
}

export function CostServiceForm({ service, saved, explain, onSaved, onCancel }: Props) {
  const [grid, setGrid] = useState<Grid>(() => costGrid(service, saved));
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const isArea = service.pricing_method === "area";

  function setAmount(sectionIndex: number, rowIndex: number, amount: string) {
    setGrid((current) => ({
      ...current,
      sections: current.sections.map((section, s) =>
        s !== sectionIndex
          ? section
          : { ...section, rows: section.rows.map((row, r) => (r === rowIndex ? { ...row, amount } : row)) },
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
              tiers:
                change === null
                  ? group.tiers.filter((tier) => tier.id !== tierId)
                  : group.tiers.map((tier) => (tier.id === tierId ? { ...tier, ...change } : tier)),
            },
      ),
    }));
  }

  function addTier(groupIndex: number) {
    setGrid((current) => ({
      ...current,
      tierGroups: current.tierGroups.map((group, index) => {
        if (index !== groupIndex) return group;
        const last = group.tiers[group.tiers.length - 1];
        const next = last && /^\d+$/.test(last.max.trim())
          ? String(Number(last.max.trim()) + 1)
          : group.tiers.length === 0
            ? "1"
            : "";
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
      if (bad.length) {
        setError({
          message: "Enter costs in cedis with at most 2 decimal places, e.g. 0.70 or 12.",
          items: bad.slice(0, 5).map((rate) => `"${rate.amount}"`),
        });
        return;
      }
      if (rates.length === 0) {
        setError({ message: "Enter at least one cost, or remove this service from the draft.", items: [] });
        return;
      }
    }
    setBusy(true);
    try {
      const draft = await setDraftServiceCosts(service.id, {
        rates,
        minimum_charge: remove ? "0" : grid.minimumCharge.trim() || "0",
        minimum_area_m2: remove || !isArea ? null : grid.minimumArea.trim() || "0",
      });
      onSaved(draft, remove);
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
      <button type="button" className="button button--secondary back-button" onClick={onCancel}>
        Back to direct costs
      </button>
      <h2>Direct costs: {service.name}</h2>
      <p className="muted">
        Enter the shop&apos;s internal costs in cedis. These amounts are private and are never shown on customer receipts.
      </p>
      <FormError error={error} />
      {service.archived && <p className="warning" role="status">Restore this service before changing its costs.</p>}
      {grid.isNew && <p className="notice">No costs are configured for this service in the draft yet.</p>}
      {grid.stale.length > 0 && (
        <p className="warning" role="status">
          This draft contains costs for archived choices or extras. Saving removes those stale entries.
        </p>
      )}
      <form onSubmit={submit} noValidate>
        {grid.sections.map((section, sectionIndex) => section.rows.length === 0 ? null : (
          <fieldset className="rate-section" key={section.component}>
            <legend>{section.title.replace("Price", "Cost").replace("prices", "costs")}</legend>
            {section.hint && <p className="field__hint">{section.hint}</p>}
            <div className="rate-grid">
              {section.rows.map((row, rowIndex) => {
                const inputId = `cost_${section.component}_${rowIndex}`;
                return (
                  <div className="rate-grid__row" key={row.key}>
                    <label htmlFor={inputId} className="rate-grid__label">{row.label}</label>
                    <span className="rate-grid__currency" aria-hidden="true">GH₵</span>
                    <input
                      id={inputId}
                      className="rate-grid__input"
                      inputMode="decimal"
                      value={row.amount}
                      onChange={(event) => setAmount(sectionIndex, rowIndex, event.target.value)}
                      maxLength={12}
                      autoComplete="off"
                      placeholder="not costed"
                      disabled={service.archived}
                    />
                    <span className="rate-grid__unit muted">{section.unit}</span>
                  </div>
                );
              })}
            </div>
          </fieldset>
        ))}

        {grid.tierGroups.map((group, groupIndex) => (
          <fieldset className="rate-section" key={group.key}>
            <legend>Cost per {service.unit_label}: {group.label}</legend>
            <p className="field__hint">By number of pages. Leave the last page count empty for “and more”.</p>
            {group.tiers.map((tier, index) => {
              const prefix = `cost_tier_${groupIndex}_${index}`;
              return (
                <div className="tier-row" key={tier.id}>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_min`}>From page</label>
                    <input id={`${prefix}_min`} inputMode="numeric" value={tier.min} onChange={(event) => setTier(groupIndex, tier.id, { min: event.target.value })} disabled={service.archived} />
                  </div>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_max`}>To page</label>
                    <input id={`${prefix}_max`} inputMode="numeric" value={tier.max} placeholder="and more" onChange={(event) => setTier(groupIndex, tier.id, { max: event.target.value })} disabled={service.archived} />
                  </div>
                  <div className="field field--short">
                    <label htmlFor={`${prefix}_amount`}>Cost (GH₵)</label>
                    <input id={`${prefix}_amount`} inputMode="decimal" value={tier.amount} onChange={(event) => setTier(groupIndex, tier.id, { amount: event.target.value })} disabled={service.archived} />
                  </div>
                  <button type="button" className="button button--secondary button--small" onClick={() => setTier(groupIndex, tier.id, null)} disabled={service.archived}>Remove</button>
                </div>
              );
            })}
            {!service.archived && (
              <button type="button" className="button button--secondary button--small button--icon" onClick={() => addTier(groupIndex)}>
                <Plus aria-hidden="true" size={14} /> Add page range
              </button>
            )}
          </fieldset>
        ))}

        <fieldset className="rate-section">
          <legend>Minimum costs</legend>
          <div className="rate-grid">
            <div className="rate-grid__row">
              <label htmlFor="minimum_cost" className="rate-grid__label">Minimum cost</label>
              <span className="rate-grid__currency" aria-hidden="true">GH₵</span>
              <input id="minimum_cost" className="rate-grid__input" inputMode="decimal" value={grid.minimumCharge} onChange={(event) => setGrid({ ...grid, minimumCharge: event.target.value })} maxLength={12} disabled={service.archived} />
              <span className="rate-grid__unit muted">per line (0 = none)</span>
            </div>
            {isArea && (
              <div className="rate-grid__row">
                <label htmlFor="minimum_cost_area" className="rate-grid__label">Minimum cost area</label>
                <span className="rate-grid__currency" aria-hidden="true" />
                <input id="minimum_cost_area" className="rate-grid__input" inputMode="decimal" value={grid.minimumArea} onChange={(event) => setGrid({ ...grid, minimumArea: event.target.value })} maxLength={10} disabled={service.archived} />
                <span className="rate-grid__unit muted">m² per piece</span>
              </div>
            )}
          </div>
        </fieldset>

        <div className="button-row">
          <button type="submit" className="button" disabled={busy || service.archived}>
            {busy ? "Saving…" : "Save direct costs"}
          </button>
          <button type="button" className="button button--secondary" disabled={busy || service.archived || grid.isNew} onClick={() => void save(true)}>
            Remove service costs
          </button>
        </div>
      </form>
    </section>
  );
}
