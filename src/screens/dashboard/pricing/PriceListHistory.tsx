import { ArrowLeft } from "lucide-react";
import { useEffect, useState } from "react";

import { getPriceList, listPriceLists, type PriceList, type ServiceRecord, type VersionSummary } from "../../../api/pricing";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime, plural } from "../../../utils/format";
import type { Explain } from "./PricingPage";
import { PriceListView } from "./PriceListView";

interface Props {
  services: ServiceRecord[];
  explain: Explain;
}

/** Every published price list, newest first. Published lists never change. */
export function PriceListHistory({ services, explain }: Props) {
  const [versions, setVersions] = useState<VersionSummary[] | null>(null);
  const [open, setOpen] = useState<PriceList | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    listPriceLists().then(
      (result) => active && setVersions(result),
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [explain]);

  async function openVersion(id: string) {
    setBusy(true);
    setError(null);
    try {
      setOpen(await getPriceList(id));
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  if (open) {
    const latest = versions?.find((version) => version.status === "published");
    return (
      <>
        <button type="button" className="button button--secondary button--icon back-button" onClick={() => setOpen(null)}>
          <ArrowLeft aria-hidden="true" size={16} />
          All price lists
        </button>
        <PriceListView priceList={open} services={services} badge={latest?.id === open.id ? "Current" : undefined} />
      </>
    );
  }

  const published = (versions ?? []).filter((version) => version.status === "published");
  const draft = (versions ?? []).find((version) => version.status === "draft");
  return (
    <>
      <FormError error={error} />
      {versions === null && !error && (
        <p className="muted" role="status">
          Loading price lists…
        </p>
      )}
      {versions !== null && published.length === 0 && (
        <p className="muted" role="status">
          No price list has been published yet.
        </p>
      )}
      {draft && <p className="muted">A draft is in progress (Draft price list tab).</p>}
      {published.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Version</th>
                <th scope="col">Published</th>
                <th scope="col">By</th>
                <th scope="col">Contents</th>
                <th scope="col">Note</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {published.map((version, index) => (
                <tr key={version.id}>
                  <td>
                    {version.version_no}
                    {index === 0 && <span className="badge badge--ok badge--small">Current</span>}
                  </td>
                  <td>{formatDateTime(version.published_at)}</td>
                  <td>{version.published_by_name ?? "—"}</td>
                  <td>
                    {plural(version.services, "service")}, {plural(version.rates, "price")}
                  </td>
                  <td>{version.note ?? "—"}</td>
                  <td className="table__actions">
                    <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => void openVersion(version.id)}>
                      View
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
