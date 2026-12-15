import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { listRequests, type PortalRequest, type RequestStatus } from "../../../api/portal";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { RequestDetail, RequestStatusBadge } from "./RequestDetail";

interface Props {
  explain: (error: unknown) => ErrorView;
  canAccept: boolean;
  canAddCustomers: boolean;
  canSeeDocuments: boolean;
  onOpenOrder: (orderId: string) => void;
}

type Filter = "waiting" | RequestStatus;

const FILTERS: { value: Filter; label: string }[] = [
  { value: "waiting", label: "Waiting for review" },
  { value: "under_review", label: "Being reviewed" },
  { value: "accepted", label: "Accepted" },
  { value: "rejected", label: "Not accepted" },
];

const REFRESH_MS = 30_000;

/** Customers' requests, newest first. "Waiting" refreshes itself every 30 seconds. */
export function RequestsTab({ explain, canAccept, canAddCustomers, canSeeDocuments, onOpenOrder }: Props) {
  const [filter, setFilter] = useState<Filter>("waiting");
  const [requests, setRequests] = useState<PortalRequest[] | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setRequests(await listRequests(filter === "waiting" ? undefined : filter));
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }, [filter, explain]);

  useEffect(() => {
    if (openId) return undefined;
    void load();
    if (filter !== "waiting") return undefined;
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load, filter, openId]);

  if (openId) {
    return (
      <RequestDetail
        requestId={openId}
        explain={explain}
        canAccept={canAccept}
        canAddCustomers={canAddCustomers}
        canSeeDocuments={canSeeDocuments}
        onOpenOrder={onOpenOrder}
        onBack={() => setOpenId(null)}
      />
    );
  }

  return (
    <section className="panel">
      <div className="toolbar">
        <div className="field">
          <label htmlFor="portal-filter">Show</label>
          <select id="portal-filter" value={filter} onChange={(event) => setFilter(event.target.value as Filter)}>
            {FILTERS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
        <div className="toolbar__end">
          <button type="button" className="button button--secondary button--icon" onClick={() => void load()}>
            <RefreshCw aria-hidden="true" size={16} />
            Refresh
          </button>
        </div>
      </div>
      <FormError error={error} />
      {requests === null && !error && <p className="muted">Loading requests…</p>}
      {requests !== null && requests.length === 0 && <p className="muted">No requests here.</p>}
      {requests !== null && requests.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Reference</th>
                <th scope="col">Customer</th>
                <th scope="col">Status</th>
                <th scope="col" className="table__amount">
                  Estimate
                </th>
                <th scope="col">Sent</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {requests.map((request) => (
                <tr key={request.id}>
                  <td>
                    <strong>{request.reference}</strong>
                  </td>
                  <td>
                    {request.customer_name}
                    <br />
                    <span className="muted">{request.phone}</span>
                  </td>
                  <td>
                    <RequestStatusBadge request={request} />
                  </td>
                  <td className="table__amount">
                    {request.estimate ?? "—"}
                    {request.unpriced_items ? <span className="muted"> + {request.unpriced_items} unpriced</span> : null}
                  </td>
                  <td>{formatDateTime(request.submitted_at)}</td>
                  <td className="table__actions">
                    <button type="button" className="button button--secondary button--small" onClick={() => setOpenId(request.id)}>
                      Open
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
