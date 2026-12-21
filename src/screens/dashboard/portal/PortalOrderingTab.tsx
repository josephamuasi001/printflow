import { useEffect, useMemo, useState, type FormEvent } from "react";

import { getPortalStatus, savePaymentDetails, savePrintOptions, type PortalStatus } from "../../../api/portal";
import { listServices, type ServiceRecord } from "../../../api/pricing";
import { FormError, Notice, type ErrorView } from "../../../components/Form";

/** Same limits as backend/app/services/portal/settings.py (the backend checks again). */
const MOMO_NUMBER_MAX = 30;
const MOMO_NAME_MAX = 80; // the same limits as Settings -> Shop details

interface Props {
  explain: (error: unknown) => ErrorView;
}

/**
 * What customers order from their phones (Phase 12), for the Owner/Admin
 * (`portal.manage`): the printing service (A4, standard paper) and its
 * lamination extra, and the shop's MoMo details for customers who pay by
 * Mobile Money. Prices always come from the published price list.
 */
export function PortalOrderingTab({ explain }: Props) {
  const [status, setStatus] = useState<PortalStatus | null>(null);
  const [services, setServices] = useState<ServiceRecord[] | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([getPortalStatus(), listServices(false)]).then(
      ([nextStatus, nextServices]) => {
        setStatus(nextStatus);
        setServices(nextServices);
      },
      (caught: unknown) => setError(explain(caught)),
    );
  }, [explain]);

  if (!status || !services) {
    return (
      <section className="panel">
        <FormError error={error} />
        {!error && <p className="muted">Loading…</p>}
      </section>
    );
  }

  const saved = (next: PortalStatus, text: string) => {
    setStatus(next);
    setError(null);
    setMessage(text);
  };

  return (
    <>
      <section className="panel">
        <h2>Ordering from phones</h2>
        <p className="status-row status-row--start">
          <span className={status.ordering_available ? "status-dot status-dot--ok" : "status-dot status-dot--error"} aria-hidden="true" />
          {status.ordering_available
            ? "Customers can order and see their price on their phones."
            : `Customers cannot order from their phones yet: ${status.ordering_problem ?? "not set up."}`}
        </p>
        {!status.enabled && <p className="muted">The portal itself is turned off (see "Set up and QR code").</p>}
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />
      </section>

      <PrintOptionsForm
        key={`print-${status.print_service_id}-${status.lamination_addon}`}
        status={status}
        services={services}
        explain={explain}
        onSaved={saved}
      />
      <MomoForm key={`momo-${status.momo_number}-${status.momo_name}`} status={status} explain={explain} onSaved={saved} />
    </>
  );
}

function PrintOptionsForm({
  status,
  services,
  explain,
  onSaved,
}: {
  status: PortalStatus;
  services: ServiceRecord[];
  explain: (error: unknown) => ErrorView;
  onSaved: (next: PortalStatus, message: string) => void;
}) {
  const printing = useMemo(() => services.filter((s) => s.pricing_method === "printing" && !s.archived), [services]);
  const [serviceId, setServiceId] = useState(status.print_service_id ?? "");
  const [lamination, setLamination] = useState(status.lamination_addon ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const chosen = printing.find((s) => s.id === serviceId) ?? null;
  const extras = chosen ? chosen.addons.filter((a) => a.basis === "flat" && !a.archived) : [];
  const missing = status.print_service_id !== null && !printing.some((s) => s.id === status.print_service_id);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const next = await savePrintOptions({ service_id: serviceId || null, lamination_addon: serviceId && lamination ? lamination : null });
      onSaved(next, serviceId ? "Saved. Customers order with this service." : "Saved. Ordering from phones is off.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} noValidate>
      <h2>Printing service</h2>
      <p className="muted">
        Customers print PDF files and photos on A4 standard paper, in black and white or colour, single- or double-sided.
        Choose the printing service that holds these prices. The price customers see comes from the published price list.
      </p>
      {missing && <p className="warning">The service chosen before is archived or no longer a printing service. Choose another.</p>}
      <div className="form-grid form-grid--top">
        <div className="field">
          <label htmlFor="portal-print-service">Service</label>
          <select
            id="portal-print-service"
            value={serviceId}
            onChange={(event) => {
              setServiceId(event.target.value);
              setLamination("");
            }}
          >
            <option value="">None (ordering from phones off)</option>
            {printing.map((service) => (
              <option key={service.id} value={service.id}>
                {service.name}
              </option>
            ))}
          </select>
          {printing.length === 0 && (
            <p className="field__hint">No printing services yet. Add one under Pricing (priced by "Printing").</p>
          )}
        </div>
        <div className="field">
          <label htmlFor="portal-lamination">Lamination extra</label>
          <select id="portal-lamination" value={lamination} disabled={!chosen} onChange={(event) => setLamination(event.target.value)}>
            <option value="">No lamination offered</option>
            {extras.map((addon) => (
              <option key={addon.key} value={addon.key}>
                {addon.label}
              </option>
            ))}
          </select>
          <p className="field__hint">A flat-fee extra of this service: charged once per file, whatever the pages or copies.</p>
        </div>
      </div>
      <FormError error={error} />
      <button type="submit" className="button" disabled={busy}>
        {busy ? "Saving…" : "Save"}
      </button>
    </form>
  );
}

function MomoForm({
  status,
  explain,
  onSaved,
}: {
  status: PortalStatus;
  explain: (error: unknown) => ErrorView;
  onSaved: (next: PortalStatus, message: string) => void;
}) {
  const [number, setNumber] = useState(status.momo_number ?? "");
  const [name, setName] = useState(status.momo_name ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function save(nextNumber: string, nextName: string) {
    setBusy(true);
    setError(null);
    try {
      const next = await savePaymentDetails({ momo_number: nextNumber.trim() || null, momo_name: nextName.trim() || null });
      onSaved(next, next.momo_number ? "Saved. Customers can choose to pay by MoMo." : "Saved. MoMo is not offered to customers.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="panel"
      onSubmit={(event) => {
        event.preventDefault();
        void save(number, name);
      }}
      noValidate
    >
      <h2>Mobile Money (MoMo)</h2>
      <p className="muted">
        Customers who choose MoMo see this number and name and send the money themselves. PrintFlow cannot see MoMo
        transfers: when the money arrives, record the payment on the order as usual. Leave both empty to offer cash only.
        These are the shop's own MoMo details, the same as in Settings, Shop details.
      </p>
      <div className="form-grid form-grid--top">
        <div className="field">
          <label htmlFor="portal-momo-number">MoMo number</label>
          <input
            id="portal-momo-number"
            type="tel"
            value={number}
            maxLength={MOMO_NUMBER_MAX}
            autoComplete="off"
            onChange={(event) => setNumber(event.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="portal-momo-name">Account name</label>
          <input
            id="portal-momo-name"
            value={name}
            maxLength={MOMO_NAME_MAX}
            autoComplete="off"
            onChange={(event) => setName(event.target.value)}
          />
          <p className="field__hint">As it appears to the sender, so customers can check they are paying the shop.</p>
        </div>
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </button>
        {status.momo_number && (
          <button
            type="button"
            className="button button--secondary"
            disabled={busy}
            onClick={() => {
              setNumber("");
              setName("");
              void save("", "");
            }}
          >
            Stop offering MoMo
          </button>
        )}
      </div>
    </form>
  );
}
