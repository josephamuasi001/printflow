import { useEffect, useState } from "react";

import { listServices, methodLabel, type ServiceRecord } from "../../../api/pricing";
import { setServiceOnPortal } from "../../../api/portal";
import { FormError, Notice, type ErrorView } from "../../../components/Form";

/**
 * Which services customers may choose on the portal (owner's decision:
 * nothing is shown until the Owner/Admin ticks it). Prices still come from
 * the published price list; a ticked service without prices shows as
 * "staff will price".
 */
export function PortalServicesTab({ explain }: { explain: (error: unknown) => ErrorView }) {
  const [services, setServices] = useState<ServiceRecord[] | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    listServices(false).then(setServices, (caught: unknown) => setError(explain(caught)));
  }, [explain]);

  async function toggle(service: ServiceRecord, visible: boolean) {
    setBusyId(service.id);
    setError(null);
    setMessage(null);
    try {
      const saved = await setServiceOnPortal(service.id, visible);
      setServices((current) => current?.map((s) => (s.id === saved.id ? { ...s, portal_visible: saved.portal_visible } : s)) ?? null);
      setMessage(`${saved.name} is ${saved.portal_visible ? "now offered" : "no longer offered"} on the portal.`);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section className="panel">
      <h2>Services offered on the portal</h2>
      <p className="muted">Tick the services customers may choose for their files. Archived services are never offered.</p>
      {message && <Notice>{message}</Notice>}
      <FormError error={error} />
      {services === null && !error && <p className="muted">Loading services…</p>}
      {services !== null && services.length === 0 && <p className="muted">No services yet. Add them under Pricing.</p>}
      {services !== null && services.length > 0 && (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">Offered</th>
                <th scope="col">Service</th>
                <th scope="col">Priced by</th>
              </tr>
            </thead>
            <tbody>
              {services.map((service) => (
                <tr key={service.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Offer ${service.name} on the portal`}
                      checked={service.portal_visible}
                      disabled={busyId !== null}
                      onChange={(event) => void toggle(service, event.target.checked)}
                    />
                  </td>
                  <td>{service.name}</td>
                  <td className="muted">{methodLabel(service.pricing_method)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
