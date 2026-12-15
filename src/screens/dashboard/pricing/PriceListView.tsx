import { methodLabel, type PriceList, type ServiceRecord } from "../../../api/pricing";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { COMPONENT_LABELS, COMPONENT_ORDER, compareRates, describeRate } from "./rateGrid";

interface Props {
  priceList: PriceList;
  services: ServiceRecord[];
  /** Shown above the prices, e.g. "Current" */
  badge?: string;
}

/** A published price list, read-only: every price by service, its minimums and the taxes. */
export function PriceListView({ priceList, services, badge }: Props) {
  const byId = new Map(services.map((service) => [service.id, service]));
  return (
    <>
      <section className="panel">
        <h2>Price list {priceList.version_no}</h2>
        <span className="badges">
          {badge && <span className="badge badge--ok">{badge}</span>}
          <span className="badge">Published</span>
        </span>
        <dl className="details">
          <dt>Published</dt>
          <dd>
            {formatDateTime(priceList.published_at)}
            {priceList.published_by_name ? ` by ${priceList.published_by_name}` : ""}
          </dd>
          {priceList.note && (
            <>
              <dt>Note</dt>
              <dd>{priceList.note}</dd>
            </>
          )}
          <dt>Taxes</dt>
          <dd>{priceList.taxes.length === 0 ? "None" : priceList.taxes.map((tax) => `${tax.name} ${tax.rate_percent} %`).join(", ")}</dd>
        </dl>
      </section>

      {priceList.services.length === 0 && <p className="muted">This price list has no services.</p>}
      {priceList.services.map((entry) => {
        const service = byId.get(entry.service_id);
        // Group rates by kind (per side, special paper, extras…) in the editor's order.
        const groups = new Map<string, typeof entry.rates>();
        for (const rate of entry.rates) {
          const list = groups.get(rate.component) ?? [];
          list.push(rate);
          groups.set(rate.component, list);
        }
        const rank = (component: string) => {
          const index = COMPONENT_ORDER.indexOf(component);
          return index === -1 ? COMPONENT_ORDER.length : index;
        };
        const ordered = [...groups]
          .sort(([a], [b]) => rank(a) - rank(b))
          .map(([component, rates]) => [component, [...rates].sort((a, b) => compareRates(service, a, b))] as const);
        return (
          <section className="panel" key={entry.service_id}>
            <h2>
              {entry.service_name}
              {entry.service_archived && <span className="badge badge--small">Service archived</span>}
            </h2>
            <p className="muted">
              {methodLabel(entry.pricing_method)}
              {service ? ` · per ${service.unit_label}` : ""}
              {entry.minimum_charge_pesewas > 0 && ` · minimum charge ${formatPesewas(entry.minimum_charge_pesewas)}`}
              {entry.pricing_method === "area" && ` · minimum billable area ${entry.minimum_area_m2} m²`}
            </p>
            {ordered.map(([component, rates]) => (
              <div className="price-group" key={component}>
                <h3>{COMPONENT_LABELS[component] ?? component}</h3>
                <table className="table table--compact">
                  <tbody>
                    {rates.map((rate, index) => (
                      <tr key={index}>
                        <td>{describeRate(service, rate)}</td>
                        <td className="table__amount">{formatPesewas(rate.amount_pesewas)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </section>
        );
      })}
    </>
  );
}
