import { useCallback, useEffect, useState, type FormEvent } from "react";

import { listAudit, type AuditOutcome, type AuditPage as AuditPageData } from "../../api/audit";
import { ApiError } from "../../api/client";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import { formatDateTime } from "../../utils/format";

interface Props {
  refreshMe: () => Promise<void>;
}

const PAGE_SIZE = 50;

export function AuditPage({ refreshMe }: Props) {
  const [actionInput, setActionInput] = useState("");
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState<AuditOutcome | "">("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<AuditPageData | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [loading, setLoading] = useState(false);

  const explain = useCallback((caught: unknown): ErrorView => {
    if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
    return describeError(caught);
  }, [refreshMe]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    listAudit({ action, outcome, dateFrom, dateTo, offset }, controller.signal)
      .then(setPage)
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setError(explain(caught));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [action, dateFrom, dateTo, explain, offset, outcome]);

  const first = page && page.total > 0 ? page.offset + 1 : 0;
  const last = page ? Math.min(page.offset + page.entries.length, page.total) : 0;

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAction(actionInput.trim());
  }

  return (
    <>
      <section className="panel">
        <h2>Audit history</h2>
        <p className="muted">
          Important staff and system actions. Entries are append-only in PrintFlow; this screen does not edit or delete history.
        </p>
        <form className="toolbar" onSubmit={applyFilters}>
          <div className="field field--short">
            <label htmlFor="audit_action">Action contains</label>
            <input id="audit_action" value={actionInput} maxLength={64} onChange={(event) => setActionInput(event.target.value)} />
          </div>
          <div className="field field--short">
            <label htmlFor="audit_outcome">Outcome</label>
            <select id="audit_outcome" value={outcome} onChange={(event) => { setOutcome(event.target.value as AuditOutcome | ""); setOffset(0); }}>
              <option value="">All outcomes</option>
              <option value="success">Success</option>
              <option value="failure">Failure</option>
              <option value="denied">Denied</option>
            </select>
          </div>
          <div className="field field--short">
            <label htmlFor="audit_date_from">From</label>
            <input id="audit_date_from" type="date" value={dateFrom} max={dateTo || undefined} onChange={(event) => { setDateFrom(event.target.value); setOffset(0); }} />
          </div>
          <div className="field field--short">
            <label htmlFor="audit_date_to">To</label>
            <input id="audit_date_to" type="date" value={dateTo} min={dateFrom || undefined} onChange={(event) => { setDateTo(event.target.value); setOffset(0); }} />
          </div>
          <button type="submit" className="button button--primary">Apply filters</button>
        </form>
        <FormError error={error} />
        {loading && <p className="muted" role="status">Loading audit history…</p>}
      </section>

      {page && !loading && (
        <section className="panel">
          <div className="toolbar">
            <p className="muted">Showing {first}-{last} of {page.total}</p>
            <div className="toolbar__actions">
              <button type="button" className="button button--secondary button--small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</button>
              <button type="button" className="button button--secondary button--small" disabled={offset + PAGE_SIZE >= page.total} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</button>
            </div>
          </div>
          <div className="table-wrap">
            <table className="table table--compact audit-table">
              <thead>
                <tr>
                  <th scope="col">When</th><th scope="col">Staff</th><th scope="col">Action</th>
                  <th scope="col">Outcome</th><th scope="col">Target</th><th scope="col">Details</th>
                </tr>
              </thead>
              <tbody>
                {page.entries.map((entry) => (
                  <tr key={entry.id}>
                    <td>{formatDateTime(entry.occurred_at)}</td>
                    <td>{entry.actor_full_name ?? "System"}</td>
                    <td>{entry.action}</td>
                    <td>{entry.outcome}</td>
                    <td>{entry.target_type ? `${entry.target_type}${entry.target_id ? ` · ${entry.target_id}` : ""}` : "—"}</td>
                    <td>{entry.details ? <code>{JSON.stringify(entry.details)}</code> : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.entries.length === 0 && <p className="muted">No audit entries match these filters.</p>}
        </section>
      )}
    </>
  );
}
