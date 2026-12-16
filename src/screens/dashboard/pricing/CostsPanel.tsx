import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError } from "../../../api/client";
import {
  createCostDraft,
  discardCostDraft,
  getCurrentCostList,
  getDraftCostList,
  listCostLists,
  publishCostDraft,
  type CostDraft,
  type CostList,
} from "../../../api/costs";
import type { ServiceRecord } from "../../../api/pricing";
import { describeError, FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime, plural } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import type { Explain } from "./PricingPage";
import { CostServiceForm } from "./CostServiceForm";

interface Props {
  services: ServiceRecord[];
  explain: Explain;
}

export function CostsPanel({ services, explain }: Props) {
  const [current, setCurrent] = useState<CostList | null | undefined>(undefined);
  const [draft, setDraft] = useState<CostDraft | null | undefined>(undefined);
  const [history, setHistory] = useState<CostList[] | null>(null);
  const [selectedServiceId, setSelectedServiceId] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const showError = useCallback((caught: unknown): ErrorView => {
    if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") {
      return explain(caught);
    }
    return describeError(caught);
  }, [explain]);

  useEffect(() => {
    let active = true;
    getCurrentCostList().then(
      (result) => active && setCurrent(result),
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof ApiError && caught.code === "no_published_cost_list") setCurrent(null);
        else setError(showError(caught));
      },
    );
    getDraftCostList().then(
      (result) => active && setDraft(result),
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof ApiError && caught.code === "no_draft_cost_list") setDraft(null);
        else setError(showError(caught));
      },
    );
    listCostLists().then(
      (result) => active && setHistory(result),
      (caught: unknown) => active && setError(showError(caught)),
    );
    return () => {
      active = false;
    };
  }, [reload, showError]);

  async function startDraft(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await createCostDraft(note.trim() || null);
      setDraft(result);
      setNote("");
      setMessage(current ? `Draft started from direct-cost list ${current.version_no}.` : "Empty cost draft started.");
    } catch (caught) {
      setError(showError(caught));
    } finally {
      setBusy(false);
    }
  }

  async function discard() {
    if (!window.confirm("Discard this draft? The current published costs will not change.")) return;
    setBusy(true);
    setError(null);
    try {
      await discardCostDraft();
      setDraft(null);
      setSelectedServiceId(null);
      setMessage("Draft discarded. The current published costs are unchanged.");
    } catch (caught) {
      setError(showError(caught));
    } finally {
      setBusy(false);
    }
  }

  async function publish() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    try {
      const result = await publishCostDraft(draft.revision);
      setCurrent(result);
      setDraft(null);
      setHistory((versions) => versions ? [result, ...versions] : [result]);
      setSelectedServiceId(null);
      setMessage(`Direct-cost list ${result.version_no} published. New priced work will use available rates from this version.`);
    } catch (caught) {
      setError(showError(caught));
      if (caught instanceof ApiError && caught.code === "draft_changed") setReload((count) => count + 1);
    } finally {
      setBusy(false);
    }
  }

  const selectedService = services.find((service) => service.id === selectedServiceId);
  const saved = selectedService && draft?.services.find((entry) => entry.service_id === selectedService.id);
  if (selectedService && draft) {
    return (
      <>
        <FormError error={error} />
        <CostServiceForm
          key={`${selectedService.id}-${draft.revision}`}
          service={selectedService}
          saved={saved}
          explain={showError}
          onCancel={() => setSelectedServiceId(null)}
          onSaved={(result, removed) => {
            setDraft(result);
            setSelectedServiceId(null);
            setMessage(removed ? `Costs for ${selectedService.name} removed from the draft.` : `Costs for ${selectedService.name} saved in the draft.`);
          }}
        />
      </>
    );
  }

  return (
    <>
      <section className="panel">
        <h2>Direct costs</h2>
        <p className="muted">
          Versioned internal cost rates are private to Owner/Admin. Publishing never changes past order snapshots.
          Orders without an applicable snapshot stay uncosted.
        </p>
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />
        {current === undefined && !error && <p className="muted" role="status">Loading cost lists…</p>}
        {current === null && <p className="notice">No direct-cost list has been published. No cost amounts are prefilled.</p>}
        {current && (
          <dl className="details">
            <dt>Current version</dt><dd>{current.version_no}</dd>
            <dt>Services with costs</dt><dd>{plural(current.services.length, "service")}</dd>
            <dt>Published</dt><dd>{formatDateTime(current.published_at)}</dd>
            <dt>Published by</dt><dd>{current.published_by_name ?? "—"}</dd>
          </dl>
        )}
      </section>

      {draft === undefined && !error && <p className="muted" role="status">Checking for a draft…</p>}
      {draft === null && (
        <section className="panel narrow">
          <h2>Start a cost draft</h2>
          <p className="muted">A new draft copies the current published costs when available. Change only rates that have changed.</p>
          <form onSubmit={startDraft}>
            <div className="field">
              <label htmlFor="cost_draft_note">Note (optional)</label>
              <input id="cost_draft_note" value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} />
            </div>
            <button type="submit" className="button" disabled={busy}>Start draft</button>
          </form>
        </section>
      )}

      {draft && (
        <section className="panel">
          <h2>Draft direct-cost list</h2>
          <p className="muted">
            {draft.based_on_version_id ? `Based on version ${current?.version_no ?? "previous"}. ` : "No existing costs copied. "}
            Revision {draft.revision}. Publishing creates a permanent version.
          </p>
          {draft.note && <p>Note: {draft.note}</p>}
          {draft.problems.length > 0 && (
            <div className={draft.can_publish ? "warning" : "form-error"} role={draft.can_publish ? "status" : "alert"}>
              <ul>
                {draft.problems.map((problem, index) => <li key={`${problem.code}-${index}`}>{problem.message}</li>)}
              </ul>
            </div>
          )}
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th scope="col">Service</th><th scope="col">Draft direct cost</th><th scope="col" className="table__actions">Action</th></tr></thead>
              <tbody>
                {services.filter((service) => !service.archived).map((service) => {
                  const entry = draft.services.find((item) => item.service_id === service.id);
                  const totalRates = entry?.rates.length ?? 0;
                  return (
                    <tr key={service.id}>
                      <th scope="row">{service.name}</th>
                      <td>{entry ? `${plural(totalRates, "rate")}; minimum ${formatPesewas(entry.minimum_charge_pesewas)}` : "Not configured (uncosted)"}</td>
                      <td className="table__actions">
                        <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => setSelectedServiceId(service.id)}>
                          {entry ? "Edit costs" : "Add costs"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="button-row">
            <button type="button" className="button" disabled={busy || !draft.can_publish} onClick={() => void publish()}>
              {busy ? "Publishing…" : "Publish cost list"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => void discard()}>Discard draft</button>
          </div>
        </section>
      )}

      {history && history.length > 0 && (
        <section className="panel">
          <h2>Published cost history</h2>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead><tr><th scope="col">Version</th><th scope="col">Published</th><th scope="col">By</th><th scope="col">Services</th><th scope="col">Note</th></tr></thead>
              <tbody>
                {history.map((version) => (
                  <tr key={version.id}>
                    <th scope="row">{version.version_no}{version.id === current?.id && <span className="badge badge--ok badge--small">Current</span>}</th>
                    <td>{formatDateTime(version.published_at)}</td>
                    <td>{version.published_by_name ?? "—"}</td>
                    <td>{plural(version.services.length, "service")}</td>
                    <td>{version.note ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
