import { useState } from "react";

import { ApiError } from "../../../api/client";
import { publishDraft, type Draft, type PriceList, type RateRecord, type ServiceRecord } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatPesewas } from "../../../utils/money";
import type { Explain } from "./PricingPage";
import { COMPONENT_LABELS, COMPONENT_ORDER, compareRates, describeRate, rateKey } from "./rateGrid";

interface Props {
  draft: Draft;
  current: PriceList | null;
  services: ServiceRecord[];
  explain: Explain;
  onPublished: (published: PriceList) => void;
  onDraftChanged: () => void;
}

interface Change {
  label: string;
  before: string;
  after: string;
  /** For ordering like the editor; minimums have none and come last. */
  rate?: RateRecord;
}

function orderChanges(service: ServiceRecord | undefined, changes: Change[]): Change[] {
  const rank = (change: Change) => (change.rate ? COMPONENT_ORDER.indexOf(change.rate.component) : COMPONENT_ORDER.length + 1);
  return [...changes].sort(
    (a, b) => rank(a) - rank(b) || (a.rate && b.rate ? compareRates(service, a.rate, b.rate) : 0),
  );
}

interface ServiceChanges {
  name: string;
  status: "new" | "removed" | "changed";
  changes: Change[];
}

/** A rate's identity, including its page range (several tiers share a selector). */
function fullKey(rate: RateRecord): string {
  return `${rateKey(rate.component, rate.selector, rate.addon_key)}|${rate.tier_min ?? ""}`;
}

function rateLabel(service: ServiceRecord | undefined, rate: RateRecord): string {
  const what = describeRate(service, rate);
  const kind = COMPONENT_LABELS[rate.component] ?? rate.component;
  return what ? `${kind}: ${what}` : kind;
}

/** What publishing would change, compared with the current list (display only: no money arithmetic). */
export function compare(draft: PriceList, current: PriceList | null, services: ServiceRecord[]): ServiceChanges[] {
  const byId = new Map(services.map((service) => [service.id, service]));
  const before = new Map((current?.services ?? []).map((entry) => [entry.service_id, entry]));
  const after = new Map(draft.services.map((entry) => [entry.service_id, entry]));
  const ids = [...new Set([...before.keys(), ...after.keys()])];
  const result: ServiceChanges[] = [];

  for (const id of ids) {
    const old = before.get(id);
    const now = after.get(id);
    const service = byId.get(id);
    const name = now?.service_name ?? old?.service_name ?? "Service";
    const changes: Change[] = [];
    const oldRates = new Map((old?.rates ?? []).map((rate) => [fullKey(rate), rate]));
    const newRates = new Map((now?.rates ?? []).map((rate) => [fullKey(rate), rate]));
    for (const [key, rate] of newRates) {
      const previous = oldRates.get(key);
      if (!previous) changes.push({ label: rateLabel(service, rate), before: "not offered", after: formatPesewas(rate.amount_pesewas), rate });
      else if (previous.amount_pesewas !== rate.amount_pesewas || previous.tier_max !== rate.tier_max) {
        changes.push({
          label: rateLabel(service, rate),
          before: formatPesewas(previous.amount_pesewas) + (previous.tier_max !== rate.tier_max ? ` (to page ${previous.tier_max ?? "any"})` : ""),
          after: formatPesewas(rate.amount_pesewas),
          rate,
        });
      }
    }
    for (const [key, rate] of oldRates) {
      if (!newRates.has(key)) changes.push({ label: rateLabel(service, rate), before: formatPesewas(rate.amount_pesewas), after: "not offered", rate });
    }
    if ((old?.minimum_charge_pesewas ?? 0) !== (now?.minimum_charge_pesewas ?? 0)) {
      changes.push({
        label: "Minimum charge",
        before: formatPesewas(old?.minimum_charge_pesewas ?? 0),
        after: formatPesewas(now?.minimum_charge_pesewas ?? 0),
      });
    }
    if (old && now && old.minimum_area_m2 !== now.minimum_area_m2) {
      changes.push({ label: "Minimum billable area", before: `${old.minimum_area_m2} m²`, after: `${now.minimum_area_m2} m²` });
    }
    if (changes.length > 0 || !old !== !now) {
      result.push({ name, status: !old ? "new" : !now ? "removed" : "changed", changes: orderChanges(service, changes) });
    }
  }
  return result.sort((a, b) => a.name.localeCompare(b.name));
}

function taxText(list: PriceList | null): string {
  if (!list || list.taxes.length === 0) return "none";
  return list.taxes.map((tax) => `${tax.name} ${tax.rate_percent} %`).join(", ");
}

export function PublishReview({ draft, current, services, explain, onPublished, onDraftChanged }: Props) {
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const changes = compare(draft, current, services);
  const taxesBefore = taxText(current);
  const taxesAfter = taxText(draft);
  const warnings = draft.problems.filter((problem) => problem.level === "warning");
  const nextVersion = (current?.version_no ?? 0) + 1;

  async function publish() {
    setBusy(true);
    setError(null);
    try {
      onPublished(await publishDraft(draft.revision));
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === "draft_changed") {
        onDraftChanged();
        return;
      }
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h2>Review and publish</h2>
      <p>
        Publishing makes this draft <strong>price list {nextVersion}</strong>. From then on, new order lines use it. It can
        never be changed afterwards: later changes need a new draft. Orders already priced keep their prices.
      </p>
      <FormError error={error} />

      <h3 className="section-heading">
        Changes compared with {current ? `the current price list (version ${current.version_no})` : "no price list (first publication)"}
      </h3>
      {changes.length === 0 && taxesBefore === taxesAfter ? (
        <p className="muted">No price changes.</p>
      ) : (
        changes.map((service) => (
          <div className="subpanel" key={service.name}>
            <h3>
              {service.name}{" "}
              {service.status === "new" && <span className="badge badge--ok badge--small">Newly priced</span>}
              {service.status === "removed" && <span className="badge badge--error badge--small">No longer priced</span>}
            </h3>
            {service.changes.length > 0 && (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th scope="col">Price</th>
                      <th scope="col">Now</th>
                      <th scope="col">After publishing</th>
                    </tr>
                  </thead>
                  <tbody>
                    {service.changes.map((change, index) => (
                      <tr key={index}>
                        <td>{change.label}</td>
                        <td>{change.before}</td>
                        <td>
                          <strong>{change.after}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ))
      )}
      {taxesBefore !== taxesAfter && (
        <p>
          Taxes: {taxesBefore} → <strong>{taxesAfter}</strong>
        </p>
      )}

      {warnings.length > 0 && (
        <div className="warning" role="status">
          <p className="warning__title">Please check</p>
          <ul>
            {warnings.map((problem, index) => (
              <li key={index}>{problem.message}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="button-row">
        <button type="button" className="button" disabled={busy || !draft.can_publish} onClick={() => void publish()}>
          {busy ? "Publishing…" : `Publish as price list ${nextVersion}`}
        </button>
      </div>
    </section>
  );
}
