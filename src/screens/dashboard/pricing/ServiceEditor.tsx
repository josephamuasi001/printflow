import { ArrowLeft, Plus } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import {
  addAddon,
  addChoice,
  addOption,
  BASIS_OPTIONS,
  basisLabel,
  CATEGORY_OPTIONS,
  categoryLabel,
  LIMITS,
  methodLabel,
  PACKAGE_OPTION,
  PAPER_SIZE,
  PAPER_STOCK,
  setServiceArchived,
  updateAddon,
  updateChoice,
  updateOption,
  updateService,
  type AddonBasis,
  type Category,
  type ChoiceRecord,
  type OptionRecord,
  type ServiceRecord,
} from "../../../api/pricing";
import { Field, FormError, Notice, SelectField, type ErrorView } from "../../../components/Form";
import type { Explain } from "./PricingPage";

interface Props {
  service: ServiceRecord;
  message?: string;
  explain: Explain;
  onSaved: (record: ServiceRecord) => void;
  onBack: () => void;
}

/**
 * One service: its details, options and choices, and extras. Nothing is ever
 * deleted: items are archived and can be restored. Prices are NOT here: they
 * live in the price list (Draft price list tab), so a change of price never
 * rewrites history.
 */
export function ServiceEditor({ service, message: initialMessage, explain, onSaved, onBack }: Props) {
  const [message, setMessage] = useState<string | undefined>(initialMessage);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [confirmArchive, setConfirmArchive] = useState(false);

  /** Run one change; the backend answers with the whole updated service. */
  async function run(change: () => Promise<ServiceRecord>, done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    setMessage(undefined);
    try {
      onSaved(await change());
      setMessage(done);
      return true;
    } catch (caught) {
      setError(explain(caught));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const fixedOptions = service.pricing_method === "printing" || service.pricing_method === "package";
  const readOnly = service.archived;

  return (
    <>
      <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
        <ArrowLeft aria-hidden="true" size={16} />
        All services
      </button>

      <section className="panel">
        <h2>{service.name}</h2>
        <span className="badges">
          {service.archived ? <span className="badge">Archived</span> : <span className="badge badge--ok">Active</span>}
        </span>
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />

        {editing ? (
          <ServiceDetailsForm
            service={service}
            busy={busy}
            onSubmit={async (changes) => {
              if (Object.keys(changes).length === 0) {
                setEditing(false);
                return;
              }
              if (await run(() => updateService(service.id, changes), "Service details saved.")) setEditing(false);
            }}
            onCancel={() => setEditing(false)}
          />
        ) : (
          <>
            <dl className="details">
              <dt>Category</dt>
              <dd>{categoryLabel(service.category)}</dd>
              <dt>Priced</dt>
              <dd>
                {methodLabel(service.pricing_method)} (unit: {service.unit_label}
                {service.quantity_decimals > 0 ? `, up to ${service.quantity_decimals} decimal places` : ""})
              </dd>
              <dt>Description</dt>
              <dd className="preserve-lines">{service.description ?? "—"}</dd>
            </dl>
            <div className="button-row">
              {!readOnly && (
                <button type="button" className="button button--secondary" disabled={busy} onClick={() => setEditing(true)}>
                  Edit details
                </button>
              )}
              {service.archived ? (
                <button
                  type="button"
                  className="button button--secondary"
                  disabled={busy}
                  onClick={() => void run(() => setServiceArchived(service.id, false), "Service restored.")}
                >
                  Restore service
                </button>
              ) : (
                <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmArchive(true)}>
                  Archive service
                </button>
              )}
            </div>
          </>
        )}

        {confirmArchive && !service.archived && (
          <div className="confirm" role="alertdialog" aria-labelledby="confirm-archive-service">
            <p id="confirm-archive-service">
              Archive <strong>{service.name}</strong>? It can no longer be chosen for new work. Orders already priced with it
              keep their prices. Remove its prices from the draft price list before publishing.
            </p>
            <div className="button-row">
              <button
                type="button"
                className="button button--danger"
                disabled={busy}
                onClick={() =>
                  void run(() => setServiceArchived(service.id, true), "Service archived.").then(() => setConfirmArchive(false))
                }
              >
                {busy ? "Archiving…" : "Yes, archive"}
              </button>
              <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmArchive(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="panel">
        <h2>Options and choices</h2>
        <p className="muted">
          {service.pricing_method === "printing"
            ? "Add the paper sizes and papers you offer. Colour is fixed. Mark one paper (e.g. bond) as standard: it has no surcharge."
            : service.pricing_method === "package"
              ? "Add each package, with its components or milestones."
              : "Options are what staff choose when pricing this service (e.g. complexity, binding method, material)."}
        </p>
        {service.options.length === 0 && <p className="muted">No options: one price for this service.</p>}
        {service.options.map((option) => (
          <OptionEditor key={option.id} option={option} busy={busy} readOnly={readOnly} run={run} />
        ))}
        {!fixedOptions && !readOnly && (
          <AddForm
            idPrefix="new_option"
            label="New option"
            button="Add option"
            placeholder="e.g. Complexity"
            busy={busy}
            onAdd={(label) => run(() => addOption(service.id, label), `Option "${label.trim()}" added.`)}
          />
        )}
      </section>

      <section className="panel">
        <h2>Extras</h2>
        <p className="muted">Optional additions charged on top, e.g. eyelets per item, hemming per metre, design as a flat fee.</p>
        {service.addons.length === 0 ? (
          <p className="muted">No extras.</p>
        ) : (
          <ul className="item-list">
            {service.addons.map((addon) => (
              <li key={addon.id} className={addon.archived ? "item-list__item item-list__item--archived" : "item-list__item"}>
                <ItemLabel
                  idPrefix={`addon_${addon.key}`}
                  label={addon.label}
                  detail={basisLabel(addon.basis)}
                  archived={addon.archived}
                  busy={busy}
                  readOnly={readOnly}
                  onRename={(label) => run(() => updateAddon(addon.id, { label }), "Extra renamed.")}
                  onArchive={(archived) =>
                    run(() => updateAddon(addon.id, { archived }), archived ? "Extra archived." : "Extra restored.")
                  }
                />
              </li>
            ))}
          </ul>
        )}
        {!readOnly && <NewAddonForm busy={busy} onAdd={(label, basis) => run(() => addAddon(service.id, { label, basis }), "Extra added.")} />}
      </section>
    </>
  );
}

// --- service details --------------------------------------------------------------------------

function ServiceDetailsForm({
  service,
  busy,
  onSubmit,
  onCancel,
}: {
  service: ServiceRecord;
  busy: boolean;
  onSubmit: (changes: Parameters<typeof updateService>[1]) => Promise<void>;
  onCancel: () => void;
}) {
  const [name, setName] = useState(service.name);
  const [category, setCategory] = useState<Category>(service.category);
  const [unit, setUnit] = useState(service.unit_label);
  const [decimals, setDecimals] = useState(String(service.quantity_decimals) as "0" | "1" | "2");
  const [description, setDescription] = useState(service.description ?? "");

  function submit(event: FormEvent) {
    event.preventDefault();
    // Send only what changed.
    const changes: Parameters<typeof updateService>[1] = {};
    if (name !== service.name) changes.name = name;
    if (category !== service.category) changes.category = category;
    if (unit !== service.unit_label) changes.unit_label = unit;
    if (Number(decimals) !== service.quantity_decimals) changes.quantity_decimals = Number(decimals);
    const newDescription = description.trim() ? description : null;
    if (newDescription !== service.description) changes.description = newDescription;
    void onSubmit(changes);
  }

  return (
    <form onSubmit={submit} noValidate className="subpanel">
      <h3>Edit details</h3>
      <Field id="edit_service_name" label="Name" value={name} onChange={setName} autoComplete="off" maxLength={LIMITS.nameMax} />
      <SelectField id="edit_service_category" label="Category" value={category} options={CATEGORY_OPTIONS} onChange={setCategory} />
      <Field id="edit_service_unit" label="Unit" value={unit} onChange={setUnit} autoComplete="off" maxLength={LIMITS.unitLabelMax} />
      {service.pricing_method === "per_unit" && (
        <SelectField
          id="edit_service_decimals"
          label="Quantities"
          value={decimals}
          options={[
            { value: "0", label: "Whole numbers only" },
            { value: "1", label: "Up to 1 decimal place" },
            { value: "2", label: "Up to 2 decimal places" },
          ]}
          onChange={setDecimals}
        />
      )}
      <div className="field">
        <label htmlFor="edit_service_description">Description (optional)</label>
        <textarea
          id="edit_service_description"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          maxLength={LIMITS.descriptionMax}
          rows={2}
        />
      </div>
      <p className="field__hint">The way the service is priced cannot change. Create a new service instead.</p>
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Saving…" : "Save details"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

// --- options and choices ------------------------------------------------------------------------

type Run = (change: () => Promise<ServiceRecord>, done: string) => Promise<boolean>;

function OptionEditor({ option, busy, readOnly, run }: { option: OptionRecord; busy: boolean; readOnly: boolean; run: Run }) {
  const locked = readOnly || option.archived;
  const choicesFixed = option.key === "colour";
  return (
    <div className={option.archived ? "subpanel subpanel--archived" : "subpanel"}>
      <div className="item-heading">
        <ItemLabel
          idPrefix={`option_${option.key}`}
          label={option.label}
          heading
          detail={option.is_system ? "required" : undefined}
          archived={option.archived}
          busy={busy}
          readOnly={readOnly}
          canArchive={!option.is_system}
          onRename={(label) => run(() => updateOption(option.id, { label }), "Option renamed.")}
          onArchive={(archived) => run(() => updateOption(option.id, { archived }), archived ? "Option archived." : "Option restored.")}
        />
      </div>
      {option.choices.length === 0 ? (
        <p className="muted">No choices yet.</p>
      ) : (
        <ul className="item-list">
          {option.choices.map((choice) => (
            <li key={choice.id} className={choice.archived ? "item-list__item item-list__item--archived" : "item-list__item"}>
              <ChoiceItem option={option} choice={choice} busy={busy} readOnly={locked} run={run} />
            </li>
          ))}
        </ul>
      )}
      {!locked && !choicesFixed && <NewChoiceForm option={option} busy={busy} run={run} />}
    </div>
  );
}

function choiceDetail(option: OptionRecord, choice: ChoiceRecord): string | undefined {
  if (option.key === PAPER_SIZE && choice.is_custom_size && choice.width_mm && choice.height_mm) {
    return `custom size ${choice.width_mm} × ${choice.height_mm} mm, priced by area`;
  }
  if (option.key === PAPER_STOCK && choice.is_standard) return "standard paper, no surcharge";
  if (choice.is_system) return "fixed";
  return undefined;
}

function ChoiceItem({ option, choice, busy, readOnly, run }: { option: OptionRecord; choice: ChoiceRecord; busy: boolean; readOnly: boolean; run: Run }) {
  const [editingComponents, setEditingComponents] = useState(false);
  const isPackage = option.key === PACKAGE_OPTION;
  return (
    <>
      <ItemLabel
        idPrefix={`choice_${option.key}_${choice.key}`}
        label={choice.label}
        detail={choiceDetail(option, choice)}
        archived={choice.archived}
        busy={busy}
        readOnly={readOnly || choice.is_system}
        canArchive={!choice.is_system}
        onRename={(label) => run(() => updateChoice(choice.id, { label }), "Choice renamed.")}
        onArchive={(archived) => run(() => updateChoice(choice.id, { archived }), archived ? "Choice archived." : "Choice restored.")}
        extra={
          isPackage && !readOnly && !choice.archived ? (
            <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => setEditingComponents(true)}>
              Edit components
            </button>
          ) : undefined
        }
      />
      {isPackage && choice.components.length > 0 && !editingComponents && (
        <ul className="components-list">
          {choice.components.map((component) => (
            <li key={component}>{component}</li>
          ))}
        </ul>
      )}
      {editingComponents && (
        <ComponentsForm
          idPrefix={`components_${choice.key}`}
          initial={choice.components}
          busy={busy}
          onSave={async (components) => {
            if (await run(() => updateChoice(choice.id, { components }), "Components saved.")) setEditingComponents(false);
          }}
          onCancel={() => setEditingComponents(false)}
        />
      )}
    </>
  );
}

function NewChoiceForm({ option, busy, run }: { option: OptionRecord; busy: boolean; run: Run }) {
  const [label, setLabel] = useState("");
  const [custom, setCustom] = useState(false);
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  const [standard, setStandard] = useState(false);
  const [components, setComponents] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const isSize = option.key === PAPER_SIZE;
  const isStock = option.key === PAPER_STOCK;
  const isPackage = option.key === PACKAGE_OPTION;
  const prefix = `new_choice_${option.key}`;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setLocalError(null);
    let widthMm: number | null = null;
    let heightMm: number | null = null;
    if (isSize && custom) {
      // Whole millimetres; the backend checks the allowed range again.
      if (!/^\d+$/.test(width.trim()) || !/^\d+$/.test(height.trim())) {
        setLocalError("Enter the width and height in whole millimetres.");
        return;
      }
      widthMm = Number(width.trim());
      heightMm = Number(height.trim());
    }
    const ok = await run(
      () =>
        addChoice(option.id, {
          label,
          is_custom_size: isSize && custom,
          width_mm: widthMm,
          height_mm: heightMm,
          is_standard: isStock && standard,
          components: isPackage ? splitLines(components) : undefined,
        }),
      `"${label.trim()}" added to ${option.label}.`,
    );
    if (ok) {
      setLabel("");
      setWidth("");
      setHeight("");
      setCustom(false);
      setStandard(false);
      setComponents("");
    }
  }

  const noun = isSize ? "paper size" : isStock ? "paper" : isPackage ? "package" : "choice";
  return (
    <form className="inline-add" onSubmit={(event) => void submit(event)} noValidate>
      <div className="inline-add__row">
        <div className="field">
          <label htmlFor={`${prefix}_label`}>New {noun}</label>
          <input
            id={`${prefix}_label`}
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            maxLength={LIMITS.labelMax}
            autoComplete="off"
            placeholder={isSize ? "e.g. A4" : isStock ? "e.g. Glossy art" : isPackage ? "e.g. Full thesis package" : "e.g. Plain text"}
          />
        </div>
        {isSize && (
          <label className="checkbox">
            <input type="checkbox" checked={custom} onChange={(event) => setCustom(event.target.checked)} />
            Custom size (priced by area)
          </label>
        )}
        {isStock && (
          <label className="checkbox">
            <input type="checkbox" checked={standard} onChange={(event) => setStandard(event.target.checked)} />
            Standard paper (no surcharge)
          </label>
        )}
      </div>
      {isSize && custom && (
        <div className="inline-add__row">
          <div className="field field--short">
            <label htmlFor={`${prefix}_width`}>Width (mm)</label>
            <input id={`${prefix}_width`} inputMode="numeric" value={width} onChange={(event) => setWidth(event.target.value)} maxLength={5} />
          </div>
          <div className="field field--short">
            <label htmlFor={`${prefix}_height`}>Height (mm)</label>
            <input id={`${prefix}_height`} inputMode="numeric" value={height} onChange={(event) => setHeight(event.target.value)} maxLength={5} />
          </div>
          <p className="field__hint">
            {LIMITS.minDimensionMm}-{LIMITS.maxDimensionMm} mm. A size and its dimensions cannot be changed later.
          </p>
        </div>
      )}
      {isPackage && (
        <div className="field">
          <label htmlFor={`${prefix}_components`}>Components or milestones (one per line, optional)</label>
          <textarea id={`${prefix}_components`} value={components} onChange={(event) => setComponents(event.target.value)} rows={3} />
        </div>
      )}
      {localError && (
        <p className="form-error" role="alert">
          {localError}
        </p>
      )}
      <button type="submit" className="button button--secondary button--small button--icon" disabled={busy || !label.trim()}>
        <Plus aria-hidden="true" size={14} />
        Add {noun}
      </button>
    </form>
  );
}

function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

function ComponentsForm({
  idPrefix,
  initial,
  busy,
  onSave,
  onCancel,
}: {
  idPrefix: string;
  initial: string[];
  busy: boolean;
  onSave: (components: string[]) => Promise<void>;
  onCancel: () => void;
}) {
  const [text, setText] = useState(initial.join("\n"));
  return (
    <div className="inline-add">
      <div className="field">
        <label htmlFor={idPrefix}>Components or milestones (one per line)</label>
        <textarea id={idPrefix} value={text} onChange={(event) => setText(event.target.value)} rows={4} />
      </div>
      <div className="button-row button-row--tight">
        <button type="button" className="button button--small" disabled={busy} onClick={() => void onSave(splitLines(text))}>
          Save components
        </button>
        <button type="button" className="button button--secondary button--small" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// --- extras --------------------------------------------------------------------------------------

function NewAddonForm({ busy, onAdd }: { busy: boolean; onAdd: (label: string, basis: AddonBasis) => Promise<boolean> }) {
  const [label, setLabel] = useState("");
  const [basis, setBasis] = useState<AddonBasis>("per_item");
  return (
    <form
      className="inline-add"
      onSubmit={(event) => {
        event.preventDefault();
        void onAdd(label, basis).then((ok) => ok && setLabel(""));
      }}
      noValidate
    >
      <div className="inline-add__row">
        <div className="field">
          <label htmlFor="new_addon_label">New extra</label>
          <input
            id="new_addon_label"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            maxLength={LIMITS.labelMax}
            autoComplete="off"
            placeholder="e.g. Eyelets"
          />
        </div>
        <SelectField id="new_addon_basis" label="Charged" value={basis} options={BASIS_OPTIONS} onChange={setBasis} />
      </div>
      <p className="field__hint">How an extra is charged cannot be changed later.</p>
      <button type="submit" className="button button--secondary button--small button--icon" disabled={busy || !label.trim()}>
        <Plus aria-hidden="true" size={14} />
        Add extra
      </button>
    </form>
  );
}

// --- shared pieces ----------------------------------------------------------------------------------

/** A label with rename / archive / restore actions. */
function ItemLabel({
  idPrefix,
  label,
  detail,
  heading = false,
  archived,
  busy,
  readOnly,
  canArchive = true,
  onRename,
  onArchive,
  extra,
}: {
  idPrefix: string;
  label: string;
  detail?: string;
  heading?: boolean;
  archived: boolean;
  busy: boolean;
  readOnly: boolean;
  canArchive?: boolean;
  onRename: (label: string) => Promise<boolean>;
  onArchive: (archived: boolean) => Promise<boolean>;
  extra?: ReactNode;
}) {
  const [renaming, setRenaming] = useState(false);
  const [text, setText] = useState(label);

  if (renaming) {
    return (
      <form
        className="item-row"
        onSubmit={(event) => {
          event.preventDefault();
          void onRename(text).then((ok) => ok && setRenaming(false));
        }}
        noValidate
      >
        <label htmlFor={`${idPrefix}_rename`} className="visually-hidden">
          New name for {label}
        </label>
        <input
          id={`${idPrefix}_rename`}
          className="item-row__input"
          value={text}
          onChange={(event) => setText(event.target.value)}
          maxLength={LIMITS.labelMax}
          autoComplete="off"
          autoFocus
        />
        <button type="submit" className="button button--small" disabled={busy}>
          Save
        </button>
        <button
          type="button"
          className="button button--secondary button--small"
          disabled={busy}
          onClick={() => {
            setText(label);
            setRenaming(false);
          }}
        >
          Cancel
        </button>
      </form>
    );
  }

  const Title = heading ? "h3" : "span";
  return (
    <div className="item-row">
      <Title className="item-row__label">
        {label}
        {detail && <span className="muted"> · {detail}</span>}
        {archived && <span className="badge badge--small">Archived</span>}
      </Title>
      {!readOnly && (
        <span className="button-row button-row--tight item-row__actions">
          {extra}
          {!archived && (
            <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => setRenaming(true)}>
              Rename
            </button>
          )}
          {canArchive && (
            <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => void onArchive(!archived)}>
              {archived ? "Restore" : "Archive"}
            </button>
          )}
        </span>
      )}
    </div>
  );
}

function AddForm({
  idPrefix,
  label,
  button,
  placeholder,
  busy,
  onAdd,
}: {
  idPrefix: string;
  label: string;
  button: string;
  placeholder: string;
  busy: boolean;
  onAdd: (label: string) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  return (
    <form
      className="inline-add"
      onSubmit={(event) => {
        event.preventDefault();
        void onAdd(text).then((ok) => ok && setText(""));
      }}
      noValidate
    >
      <div className="field">
        <label htmlFor={idPrefix}>{label}</label>
        <input id={idPrefix} value={text} onChange={(event) => setText(event.target.value)} maxLength={LIMITS.labelMax} autoComplete="off" placeholder={placeholder} />
      </div>
      <button type="submit" className="button button--secondary button--small button--icon" disabled={busy || !text.trim()}>
        <Plus aria-hidden="true" size={14} />
        {button}
      </button>
    </form>
  );
}
