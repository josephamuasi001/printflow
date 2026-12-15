import { ChevronLeft, Plus, RefreshCw } from "lucide-react";
import { useState, type FormEvent } from "react";

import {
  CATEGORY_OPTIONS,
  categoryLabel,
  createService,
  LIMITS,
  METHOD_OPTIONS,
  methodLabel,
  seedStarterCatalogue,
  type Category,
  type PricingMethod,
  type ServiceRecord,
} from "../../../api/pricing";
import { Field, FormError, Notice, SelectField, type ErrorView } from "../../../components/Form";
import type { Explain } from "./PricingPage";
import { ServiceEditor } from "./ServiceEditor";

interface Props {
  services: ServiceRecord[];
  explain: Explain;
  onSaved: (record: ServiceRecord) => void;
  onReload: () => void;
}

type View = { kind: "list" } | { kind: "create" } | { kind: "edit"; id: string; message?: string };

/** The service catalogue: what the shop sells and the choices for each service. */
export function ServicesTab({ services, explain, onSaved, onReload }: Props) {
  const [view, setView] = useState<View>({ kind: "list" });
  const [showArchived, setShowArchived] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [seedError, setSeedError] = useState<ErrorView | null>(null);
  const [seedMessage, setSeedMessage] = useState<string | null>(null);

  async function addStarterCatalogue() {
    setSeeding(true);
    setSeedError(null);
    setSeedMessage(null);
    try {
      const result = await seedStarterCatalogue();
      setSeedMessage(
        `Created ${result.services_created} services and ${result.rates_seeded} confirmed print rates in an unpublished draft. Open Draft price list to complete the remaining prices before publishing.`,
      );
      onReload();
    } catch (caught) {
      setSeedError(explain(caught));
    } finally {
      setSeeding(false);
    }
  }

  if (view.kind === "create") {
    return (
      <section className="panel narrow">
        <button type="button" className="button button--secondary button--icon back-button" onClick={() => setView({ kind: "list" })}>
          <ChevronLeft aria-hidden="true" size={16} />
          Back to services
        </button>
        <h2>Add service</h2>
        <NewServiceForm
          explain={explain}
          onSaved={(record) => {
            onSaved(record);
            setView({ kind: "edit", id: record.id, message: "Service added. Add its choices below, then price it in the draft price list." });
          }}
          onCancel={() => setView({ kind: "list" })}
        />
      </section>
    );
  }

  if (view.kind === "edit") {
    const service = services.find((candidate) => candidate.id === view.id);
    if (service) {
      return (
        <ServiceEditor
          key={service.id}
          service={service}
          message={view.message}
          explain={explain}
          onSaved={onSaved}
          onBack={() => setView({ kind: "list" })}
        />
      );
    }
  }

  const shown = services.filter((service) => showArchived || !service.archived);
  return (
    <>
      <div className="toolbar">
        <button type="button" className="button button--icon" onClick={() => setView({ kind: "create" })}>
          <Plus aria-hidden="true" size={16} />
          Add service
        </button>
        <button type="button" className="button button--secondary button--icon" onClick={onReload}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
        <label className="checkbox toolbar__end">
          <input type="checkbox" checked={showArchived} onChange={(event) => setShowArchived(event.target.checked)} />
          Show archived
        </label>
      </div>

      {seedMessage && <Notice>{seedMessage}</Notice>}

      {services.length === 0 && (
        <section className="panel narrow">
          <h2>Start with the pricing catalogue</h2>
          <p>
            Add the starter services and only the printing rates that have been confirmed. All other prices stay unset in a
            draft and must be completed before it can be published.
          </p>
          <FormError error={seedError} />
          <button type="button" className="button" disabled={seeding} onClick={() => void addStarterCatalogue()}>
            {seeding ? "Adding starter catalogue…" : "Add starter catalogue"}
          </button>
        </section>
      )}

      {shown.length === 0 ? (
        <p className="muted" role="status">
          No services yet. Use Add service to describe what the shop sells (printing, scanning, binding…). Prices are entered
          afterwards, in the draft price list.
        </p>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Service</th>
                <th scope="col">Category</th>
                <th scope="col">Priced</th>
                <th scope="col">Choices</th>
                <th scope="col">Status</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {shown.map((service) => (
                <tr key={service.id} className={service.archived ? "table__row--inactive" : undefined}>
                  <td>{service.name}</td>
                  <td>{categoryLabel(service.category)}</td>
                  <td>
                    {methodLabel(service.pricing_method)}
                    <span className="muted"> · per {service.unit_label}</span>
                  </td>
                  <td>{summariseOptions(service)}</td>
                  <td>{service.archived ? <span className="badge">Archived</span> : <span className="badge badge--ok">Active</span>}</td>
                  <td className="table__actions">
                    <button
                      type="button"
                      className="button button--secondary button--small"
                      onClick={() => setView({ kind: "edit", id: service.id })}
                    >
                      Open
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function summariseOptions(service: ServiceRecord): string {
  const options = service.options.filter((option) => !option.archived);
  if (options.length === 0) return "—";
  return options
    .map((option) => `${option.label}: ${option.choices.filter((choice) => !choice.archived).length}`)
    .join(", ");
}

/** Sensible unit names to start from; the owner can type any. */
const DEFAULT_UNITS: Record<PricingMethod, string> = {
  printing: "side",
  per_unit: "page",
  tiered: "document",
  area: "banner",
  package: "package",
};

function NewServiceForm({
  explain,
  onSaved,
  onCancel,
}: {
  explain: Explain;
  onSaved: (record: ServiceRecord) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [category, setCategory] = useState<Category>("printing");
  const [method, setMethod] = useState<PricingMethod>("printing");
  const [unit, setUnit] = useState(DEFAULT_UNITS.printing);
  const [decimals, setDecimals] = useState<"0" | "1" | "2">("0");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  function chooseMethod(value: PricingMethod) {
    if (unit === DEFAULT_UNITS[method]) setUnit(DEFAULT_UNITS[value]);
    setMethod(value);
    if (value !== "per_unit") setDecimals("0");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await createService({
          name,
          category,
          pricing_method: method,
          unit_label: unit,
          quantity_decimals: Number(decimals),
          description: description.trim() ? description : null,
        }),
      );
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  const methodHint = METHOD_OPTIONS.find((option) => option.value === method)?.hint;
  return (
    <form onSubmit={(event) => void submit(event)} noValidate>
      <FormError error={error} />
      <Field id="service_name" label="Name" value={name} onChange={setName} autoComplete="off" maxLength={LIMITS.nameMax} autoFocus />
      <SelectField id="service_category" label="Category" value={category} options={CATEGORY_OPTIONS} onChange={setCategory} />
      <SelectField
        id="service_method"
        label="How it is priced"
        value={method}
        options={METHOD_OPTIONS.map(({ value, label }) => ({ value, label }))}
        onChange={chooseMethod}
        hint={`${methodHint ?? ""} This cannot be changed later.`}
      />
      <Field
        id="service_unit"
        label="Unit"
        value={unit}
        onChange={setUnit}
        autoComplete="off"
        maxLength={LIMITS.unitLabelMax}
        hint="What one is called on prices and orders: side, page, document, hour, banner…"
      />
      {method === "per_unit" && (
        <SelectField
          id="service_decimals"
          label="Quantities"
          value={decimals}
          options={[
            { value: "0", label: "Whole numbers only" },
            { value: "1", label: "Up to 1 decimal place (e.g. 1.5 hours)" },
            { value: "2", label: "Up to 2 decimal places" },
          ]}
          onChange={setDecimals}
        />
      )}
      <div className="field">
        <label htmlFor="service_description">Description (optional)</label>
        <textarea
          id="service_description"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          maxLength={LIMITS.descriptionMax}
          rows={2}
        />
      </div>
      {method === "printing" && (
        <p className="field__hint">
          Printing services get three fixed options: paper size, colour (black and white / colour) and paper stock. You add
          the sizes and papers next.
        </p>
      )}
      {method === "package" && <p className="field__hint">Package services get one fixed option, Package. You add the packages next.</p>}
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Adding…" : "Add service"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
