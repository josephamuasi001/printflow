import { ArrowLeft, FilePlus2, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError } from "../../../api/client";
import {
  createDraft,
  discardDraft,
  getCurrentPriceList,
  getDraft,
  LIMITS,
  methodLabel,
  setDraftTaxes,
  updateDraftNote,
  type Draft,
  type PriceList,
  type ServiceRecord,
} from "../../../api/pricing";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime, plural } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import type { Explain } from "./PricingPage";
import { PublishReview } from "./PublishReview";
import { ServicePricesForm } from "./ServicePricesForm";

interface Props {
  services: ServiceRecord[];
  explain: Explain;
}

type View = { kind: "overview" } | { kind: "service"; serviceId: string } | { kind: "taxes" } | { kind: "publish" };

/**
 * The draft price list: the only price list that can be changed. It starts as
 * a copy of the current published list. Publishing makes it the new current
 * list (version N+1) and it can never change again; orders already priced keep
 * the list they were priced with.
 */
export function DraftEditor({ services, explain }: Props) {
  // undefined = loading; null = no draft.
  const [draft, setDraft] = useState<Draft | null | undefined>(undefined);
  const [current, setCurrent] = useState<PriceList | null | undefined>(undefined);
  const [view, setView] = useState<View>({ kind: "overview" });
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [reloadCount, setReloadCount] = useState(0);

  useEffect(() => {
    let active = true;
    getDraft().then(
      (result) => active && setDraft(result),
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof ApiError && caught.status === 404) setDraft(null);
        else setError(explain(caught));
      },
    );
    getCurrentPriceList().then(
      (result) => active && setCurrent(result),
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof ApiError && caught.code === "no_published_price_list") setCurrent(null);
        else setError(explain(caught));
      },
    );
    return () => {
      active = false;
    };
  }, [explain, reloadCount]);

  const reload = useCallback(() => setReloadCount((count) => count + 1), []);
  const saved = useCallback((result: Draft, done: string) => {
    setDraft(result);
    setMessage(done);
    setView({ kind: "overview" });
  }, []);

  if (draft === undefined || current === undefined) {
    return (
      <>
        <FormError error={error} />
        {!error && (
          <p className="muted" role="status">
            Loading the draft price list…
          </p>
        )}
      </>
    );
  }

  if (draft === null) {
    return (
      <StartDraft
        current={current}
        message={message}
        explain={explain}
        onStarted={(result) => {
          setDraft(result);
          setMessage(current ? `Draft started from price list ${current.version_no}.` : "Draft started.");
        }}
      />
    );
  }

  const back = (
    <button type="button" className="button button--secondary button--icon back-button" onClick={() => setView({ kind: "overview" })}>
      <ArrowLeft aria-hidden="true" size={16} />
      Draft price list
    </button>
  );

  if (view.kind === "service") {
    const service = services.find((candidate) => candidate.id === view.serviceId);
    if (service) {
      return (
        <>
          {back}
          <ServicePricesForm
            key={`${service.id}-${draft.revision}`}
            service={service}
            saved={draft.services.find((entry) => entry.service_id === service.id)}
            explain={explain}
            onSaved={(result, removed) => saved(result, removed ? `Prices for ${service.name} removed from the draft.` : `Prices for ${service.name} saved in the draft.`)}
            onCancel={() => setView({ kind: "overview" })}
          />
        </>
      );
    }
  }

  if (view.kind === "taxes") {
    return (
      <>
        {back}
        <TaxesForm draft={draft} explain={explain} onSaved={(result) => saved(result, "Taxes saved in the draft.")} onCancel={() => setView({ kind: "overview" })} />
      </>
    );
  }

  if (view.kind === "publish") {
    return (
      <>
        {back}
        <PublishReview
          draft={draft}
          current={current}
          services={services}
          explain={explain}
          onPublished={(published) => {
            setDraft(null);
            setCurrent(published);
            setView({ kind: "overview" });
            setMessage(`Price list ${published.version_no} published. New work now uses these prices.`);
          }}
          onDraftChanged={() => {
            reload();
            setView({ kind: "overview" });
            setMessage("The draft was changed meanwhile (another window?). Review it again before publishing.");
          }}
        />
      </>
    );
  }

  return (
    <DraftOverview
      draft={draft}
      current={current}
      services={services}
      message={message}
      error={error}
      explain={explain}
      onChange={(result, done) => {
        setDraft(result);
        setMessage(done);
      }}
      onDiscarded={() => {
        setDraft(null);
        setMessage("Draft discarded. The current price list is unchanged.");
      }}
      onOpen={setView}
    />
  );
}

// --- no draft yet ----------------------------------------------------------------------------------

function StartDraft({
  current,
  message,
  explain,
  onStarted,
}: {
  current: PriceList | null;
  message: string | null;
  explain: Explain;
  onStarted: (draft: Draft) => void;
}) {
  const [note, setNote] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function start(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onStarted(await createDraft(note.trim() ? note : null));
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Draft price list</h2>
      {message && <Notice>{message}</Notice>}
      <FormError error={error} />
      <p>
        {current
          ? `There is no draft. A new draft starts as a copy of the current price list (version ${current.version_no}); change what you need, then publish it.`
          : "No price list has been published yet. Start a draft, enter the prices of each service, then publish it."}
      </p>
      <form onSubmit={(event) => void start(event)} noValidate>
        <div className="field">
          <label htmlFor="draft_note">Note (optional)</label>
          <input
            id="draft_note"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            maxLength={LIMITS.noteMax}
            autoComplete="off"
            placeholder="e.g. January 2027 prices"
          />
        </div>
        <button type="submit" className="button button--icon" disabled={busy}>
          <FilePlus2 aria-hidden="true" size={16} />
          {busy ? "Starting…" : "Start a draft"}
        </button>
      </form>
    </section>
  );
}

// --- the draft ------------------------------------------------------------------------------------------

function DraftOverview({
  draft,
  current,
  services,
  message,
  error: loadError,
  explain,
  onChange,
  onDiscarded,
  onOpen,
}: {
  draft: Draft;
  current: PriceList | null;
  services: ServiceRecord[];
  message: string | null;
  error: ErrorView | null;
  explain: Explain;
  onChange: (draft: Draft, done: string) => void;
  onDiscarded: () => void;
  onOpen: (view: View) => void;
}) {
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [editingNote, setEditingNote] = useState(false);
  const [note, setNote] = useState(draft.note ?? "");
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  const priced = new Map(draft.services.map((entry) => [entry.service_id, entry]));
  // Active services, plus archived ones that still have prices in the draft (an error to fix).
  const rows = services.filter((service) => !service.archived || priced.has(service.id));
  const errors = draft.problems.filter((problem) => problem.level === "error");
  const warnings = draft.problems.filter((problem) => problem.level === "warning");

  return (
    <>
      <section className="panel">
        <h2>Draft price list</h2>
        <span className="badges">
          <span className="badge badge--info">Draft</span>
          {draft.can_publish ? <span className="badge badge--ok">Ready to publish</span> : <span className="badge badge--warn">Not ready</span>}
        </span>
        {message && <Notice>{message}</Notice>}
        <FormError error={error ?? loadError} />
        <dl className="details">
          <dt>Based on</dt>
          <dd>{current && draft.based_on_version_id === current.id ? `Price list ${current.version_no} (current)` : draft.based_on_version_id ? "An earlier price list" : "Nothing (first price list)"}</dd>
          <dt>Started</dt>
          <dd>
            {formatDateTime(draft.created_at)}
            {draft.created_by_name ? ` by ${draft.created_by_name}` : ""}
          </dd>
          <dt>Note</dt>
          <dd>
            {editingNote ? (
              <form
                className="item-row"
                onSubmit={(event) => {
                  event.preventDefault();
                  void run(async () => {
                    onChange(await updateDraftNote(note.trim() ? note : null), "Note saved.");
                    setEditingNote(false);
                  });
                }}
                noValidate
              >
                <label htmlFor="draft_note_edit" className="visually-hidden">
                  Note
                </label>
                <input id="draft_note_edit" className="item-row__input" value={note} onChange={(event) => setNote(event.target.value)} maxLength={LIMITS.noteMax} autoFocus />
                <button type="submit" className="button button--small" disabled={busy}>
                  Save
                </button>
                <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => setEditingNote(false)}>
                  Cancel
                </button>
              </form>
            ) : (
              <>
                {draft.note ?? "—"}{" "}
                <button type="button" className="link-button" onClick={() => setEditingNote(true)}>
                  Edit note
                </button>
              </>
            )}
          </dd>
        </dl>

        {errors.length > 0 && (
          <div className="warning" role="status">
            <p className="warning__title">To fix before publishing</p>
            <ul>
              {errors.map((problem, index) => (
                <li key={`${problem.code}-${index}`}>{problem.message}</li>
              ))}
            </ul>
          </div>
        )}
        {warnings.length > 0 && (
          <details className="problems">
            <summary>{plural(warnings.length, "note")} (publishing is still possible)</summary>
            <ul>
              {warnings.map((problem, index) => (
                <li key={`${problem.code}-${index}`}>{problem.message}</li>
              ))}
            </ul>
          </details>
        )}

        <div className="button-row">
          <button type="button" className="button" disabled={busy || !draft.can_publish} onClick={() => onOpen({ kind: "publish" })}>
            Review and publish
          </button>
          <button type="button" className="button button--secondary button--icon" disabled={busy} onClick={() => setConfirmDiscard(true)}>
            <Trash2 aria-hidden="true" size={16} />
            Discard draft
          </button>
        </div>
        {confirmDiscard && (
          <div className="confirm" role="alertdialog" aria-labelledby="confirm-discard">
            <p id="confirm-discard">Discard this draft and every change in it? The current price list stays as it is.</p>
            <div className="button-row">
              <button
                type="button"
                className="button button--danger"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await discardDraft();
                    onDiscarded();
                  })
                }
              >
                {busy ? "Discarding…" : "Yes, discard"}
              </button>
              <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmDiscard(false)}>
                Keep the draft
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="panel">
        <h2>Prices by service</h2>
        {rows.length === 0 ? (
          <p className="muted">No services yet. Add them in the Services tab first.</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Service</th>
                  <th scope="col">Priced</th>
                  <th scope="col">Prices in draft</th>
                  <th scope="col">Minimum charge</th>
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((service) => {
                  const entry = priced.get(service.id);
                  return (
                    <tr key={service.id}>
                      <td>
                        {service.name}
                        {service.archived && <span className="badge badge--small badge--error">Archived</span>}
                      </td>
                      <td>{methodLabel(service.pricing_method)}</td>
                      <td>{entry ? plural(entry.rates.length, "price") : <span className="muted">Not priced</span>}</td>
                      <td>{entry && entry.minimum_charge_pesewas > 0 ? formatPesewas(entry.minimum_charge_pesewas) : "—"}</td>
                      <td className="table__actions">
                        <button
                          type="button"
                          className="button button--secondary button--small"
                          onClick={() => onOpen({ kind: "service", serviceId: service.id })}
                        >
                          {entry ? "Edit prices" : "Add prices"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <h2>Taxes</h2>
        {draft.taxes.length === 0 ? (
          <p className="muted">No taxes. Prices are charged as entered.</p>
        ) : (
          <ul className="plain-list">
            {draft.taxes.map((tax) => (
              <li key={tax.name}>
                {tax.name}: {tax.rate_percent} %
              </li>
            ))}
          </ul>
        )}
        <button type="button" className="button button--secondary" onClick={() => onOpen({ kind: "taxes" })}>
          Edit taxes
        </button>
      </section>
    </>
  );
}

// --- taxes --------------------------------------------------------------------------------------------------

function TaxesForm({ draft, explain, onSaved, onCancel }: { draft: Draft; explain: Explain; onSaved: (draft: Draft) => void; onCancel: () => void }) {
  const [rows, setRows] = useState(() => draft.taxes.map((tax, index) => ({ id: index, name: tax.name, rate: tax.rate_percent })));
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [nextId, setNextId] = useState(draft.taxes.length);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const taxes = rows.filter((row) => row.name.trim() || row.rate.trim()).map((row) => ({ name: row.name, rate_percent: row.rate }));
      onSaved(await setDraftTaxes(taxes));
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Taxes in the draft</h2>
      <p className="muted">
        Taxes are added on top of each order's total after discounts, each as a percentage of the same amount. Enable a tax
        only once you have confirmed that the shop must charge it.
      </p>
      <FormError error={error} />
      <form onSubmit={(event) => void submit(event)} noValidate>
        {rows.length === 0 && <p className="muted">No taxes.</p>}
        {rows.map((row, index) => (
          <div className="inline-add__row" key={row.id}>
            <div className="field">
              <label htmlFor={`tax_name_${row.id}`}>Tax name</label>
              <input
                id={`tax_name_${row.id}`}
                value={row.name}
                maxLength={LIMITS.taxNameMax}
                autoComplete="off"
                onChange={(event) => setRows(rows.map((other, i) => (i === index ? { ...other, name: event.target.value } : other)))}
              />
            </div>
            <div className="field field--short">
              <label htmlFor={`tax_rate_${row.id}`}>Rate (%)</label>
              <input
                id={`tax_rate_${row.id}`}
                inputMode="decimal"
                value={row.rate}
                maxLength={10}
                onChange={(event) => setRows(rows.map((other, i) => (i === index ? { ...other, rate: event.target.value } : other)))}
              />
            </div>
            <button type="button" className="button button--secondary button--small" onClick={() => setRows(rows.filter((_, i) => i !== index))}>
              Remove
            </button>
          </div>
        ))}
        {rows.length < LIMITS.maxTaxes && (
          <button
            type="button"
            className="button button--secondary button--small"
            onClick={() => {
              setRows([...rows, { id: nextId, name: "", rate: "" }]);
              setNextId(nextId + 1);
            }}
          >
            Add a tax
          </button>
        )}
        <div className="button-row">
          <button type="submit" className="button" disabled={busy}>
            {busy ? "Saving…" : "Save taxes"}
          </button>
          <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
