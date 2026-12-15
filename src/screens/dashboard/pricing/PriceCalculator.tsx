import { useState, type FormEvent } from "react";

import { calculate, type Calculation, type CalculationRequest, type ServiceRecord } from "../../../api/pricing";
import { Field, FormError, SelectField, type ErrorView } from "../../../components/Form";
import { formatBasisPoints, formatPesewas } from "../../../utils/money";
import type { Explain } from "./PricingPage";

interface Props {
  services: ServiceRecord[];
  /** Owner/Admin may also try the draft before publishing it. */
  canUseDraft: boolean;
  explain: Explain;
}

/**
 * Try a price. The frontend only collects the inputs; the backend does every
 * calculation with the current (or draft) price list and returns each charge.
 */
export function PriceCalculator({ services, canUseDraft, explain }: Props) {
  const active = services.filter((service) => !service.archived);
  const [serviceId, setServiceId] = useState(active[0]?.id ?? "");
  const service = active.find((candidate) => candidate.id === serviceId);

  if (active.length === 0) {
    return (
      <p className="muted" role="status">
        There are no services yet.
      </p>
    );
  }

  return (
    <section className="panel narrow">
      <h2>Price calculator</h2>
      <SelectField
        id="calc_service"
        label="Service"
        value={serviceId}
        options={active.map((candidate) => ({ value: candidate.id, label: candidate.name }))}
        onChange={setServiceId}
      />
      {/* key: a fresh form (and result) for each service */}
      {service && <CalculatorForm key={service.id} service={service} canUseDraft={canUseDraft} explain={explain} />}
    </section>
  );
}

function CalculatorForm({ service, canUseDraft, explain }: { service: ServiceRecord; canUseDraft: boolean; explain: Explain }) {
  const options = service.options
    .filter((option) => !option.archived)
    .map((option) => ({ ...option, choices: option.choices.filter((choice) => !choice.archived) }));
  const addons = service.addons.filter((addon) => !addon.archived);
  const method = service.pricing_method;

  const [selections, setSelections] = useState<Record<string, string>>(() =>
    Object.fromEntries(options.filter((option) => option.choices.length > 0).map((option) => [option.key, option.choices[0].key])),
  );
  const [quantity, setQuantity] = useState("1");
  const [pages, setPages] = useState("1");
  const [sides, setSides] = useState<"single" | "double">("single");
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  const [extras, setExtras] = useState<Record<string, string>>({});
  const [useDraft, setUseDraft] = useState(false);
  const [result, setResult] = useState<Calculation | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  const usesPages = method === "printing" || method === "tiered";
  const quantityLabel = method === "printing" ? "Copies" : method === "tiered" ? "Documents" : method === "area" ? "Pieces" : `Quantity (${service.unit_label})`;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);
    const pagesNumber = Number(pages.trim());
    const body: CalculationRequest = {
      service_id: service.id,
      selections,
      quantity: quantity.trim(),
      // Whole page counts only; anything else is sent as-is for the backend to refuse.
      pages: usesPages ? (Number.isInteger(pagesNumber) ? pagesNumber : -1) : null,
      sides: method === "printing" ? sides : null,
      width_m: method === "area" ? width.trim() : null,
      height_m: method === "area" ? height.trim() : null,
      addons: addons
        .map((addon) => ({ key: addon.key, quantity: (extras[addon.key] ?? "").trim() }))
        .filter((addon) => addon.quantity !== ""),
    };
    try {
      setResult(await calculate(body, useDraft));
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate>
      {service.description &&<p className="muted">{service.description}</p>}
      {options.map((option) =>
        option.choices.length === 0 ? null : (
          <SelectField
            key={option.key}
            id={`calc_option_${option.key}`}
            label={option.label}
            value={selections[option.key] ?? ""}
            options={option.choices.map((choice) => ({ value: choice.key, label: choice.label }))}
            onChange={(value) => setSelections((current) => ({ ...current, [option.key]: value }))}
          />
        ),
      )}
      {usesPages && (
        <Field id="calc_pages" label={method === "printing" ? "Pages per copy" : "Pages per document"} value={pages} onChange={setPages} autoComplete="off" />
      )}
      {method === "printing" && (
        <SelectField
          id="calc_sides"
          label="Sides"
          value={sides}
          options={[
            { value: "single", label: "Single-sided" },
            { value: "double", label: "Double-sided" },
          ]}
          onChange={setSides}
        />
      )}
      {method === "area" && (
        <>
          <Field id="calc_width" label="Width (metres)" value={width} onChange={setWidth} autoComplete="off" hint="For example 1.5" />
          <Field id="calc_height" label="Height (metres)" value={height} onChange={setHeight} autoComplete="off" />
        </>
      )}
      <Field id="calc_quantity" label={quantityLabel} value={quantity} onChange={setQuantity} autoComplete="off" />

      {addons.length > 0 && (
        <fieldset className="rate-section">
          <legend>Extras</legend>
          {addons.map((addon) =>
            addon.basis === "flat" ? (
              <label className="checkbox" key={addon.key}>
                <input
                  type="checkbox"
                  checked={extras[addon.key] === "1"}
                  onChange={(event) => setExtras((current) => ({ ...current, [addon.key]: event.target.checked ? "1" : "" }))}
                />
                {addon.label}
              </label>
            ) : (
              <Field
                key={addon.key}
                id={`calc_addon_${addon.key}`}
                label={`${addon.label} (${addon.basis === "per_item" ? "items" : "metres"})`}
                value={extras[addon.key] ?? ""}
                onChange={(value) => setExtras((current) => ({ ...current, [addon.key]: value }))}
                autoComplete="off"
                required={false}
                hint="Leave empty for none."
              />
            ),
          )}
        </fieldset>
      )}

      {canUseDraft && (
        <label className="checkbox">
          <input type="checkbox" checked={useDraft} onChange={(event) => setUseDraft(event.target.checked)} />
          Use the draft price list (not yet published)
        </label>
      )}

      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Calculating…" : "Calculate"}
        </button>
      </div>

      {result && <CalculationResult result={result} />}
    </form>
  );
}

function CalculationResult({ result }: { result: Calculation }) {
  return (
    <div className="calc-result" role="status" aria-live="polite">
      <h3>
        {result.is_draft ? "With the draft price list" : `With price list ${result.version_no}`}
        {result.is_draft && <span className="badge badge--warn badge--small">Draft</span>}
      </h3>
      <div className="table-wrap">
        <table className="table table--compact">
          <thead>
            <tr>
              <th scope="col">Charge</th>
              <th scope="col">Quantity</th>
              <th scope="col">Unit price</th>
              <th scope="col" className="table__amount">
                Amount
              </th>
            </tr>
          </thead>
          <tbody>
            {result.charges.map((charge, index) => (
              <tr key={index}>
                <td>
                  {charge.label}
                  {charge.includes.length > 0 && <span className="muted"> (includes {charge.includes.join(", ")})</span>}
                </td>
                <td>
                  {charge.quantity} {charge.unit}
                </td>
                <td>{formatPesewas(charge.unit_price_pesewas)}</td>
                <td className="table__amount">{formatPesewas(charge.amount_pesewas)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <th scope="row" colSpan={3}>
                Subtotal
              </th>
              <td className="table__amount">{formatPesewas(result.subtotal_pesewas)}</td>
            </tr>
            {result.taxes.map((tax) => (
              <tr key={tax.name}>
                <th scope="row" colSpan={3}>
                  {tax.name} ({formatBasisPoints(tax.rate_basis_points)})
                </th>
                <td className="table__amount">{formatPesewas(tax.amount_pesewas)}</td>
              </tr>
            ))}
            <tr className="table__total">
              <th scope="row" colSpan={3}>
                Total
              </th>
              <td className="table__amount">{formatPesewas(result.total_pesewas)}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      {(result.printed_sides !== null || result.billable_area_m2 !== null) && (
        <p className="muted">
          {result.printed_sides !== null && `${result.printed_sides} printed sides on ${result.sheets} sheets. `}
          {result.billable_area_m2 !== null && `Area ${result.area_m2} m² per piece, charged as ${result.billable_area_m2} m².`}
        </p>
      )}
    </div>
  );
}
