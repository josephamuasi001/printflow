import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

import { listAudit, type AuditOutcome, type AuditPage as AuditPageData } from "../../api/audit";
import { ApiError } from "../../api/client";
import { Empty } from "../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import { formatDateTime } from "../../utils/format";

interface Props {
  refreshMe: () => Promise<void>;
}

const PAGE_SIZE = 50;

// The outcome reads as a coloured badge, always with its word.
const OUTCOME_BADGE: Record<string, string> = { success: "badge--ok", failure: "badge--error", denied: "badge--warn" };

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
    <section className="panel panel--flush">
      <header className="panel__header">
        <div>
          <h2>Audit history</h2>
          <p className="muted">Important staff and system actions. Entries are append-only; this screen does not edit or delete history.</p>
        </div>
      </header>
      <form className="panel-filters filters audit-filters" onSubmit={applyFilters}>
        <label className="filters__item" htmlFor="audit_action">
          Action contains
          <input id="audit_action" value={actionInput} maxLength={64} placeholder="e.g. payment" onChange={(event) => setActionInput(event.target.value)} />
        </label>
        <label className="filters__item" htmlFor="audit_outcome">
          Outcome
          <select id="audit_outcome" value={outcome} onChange={(event) => { setOutcome(event.target.value as AuditOutcome | ""); setOffset(0); }}>
            <option value="">All outcomes</option>
            <option value="success">Success</option>
            <option value="failure">Failure</option>
            <option value="denied">Denied</option>
          </select>
        </label>
        <label className="filters__item" htmlFor="audit_date_from">
          From
          <input id="audit_date_from" type="date" value={dateFrom} max={dateTo || undefined} onChange={(event) => { setDateFrom(event.target.value); setOffset(0); }} />
        </label>
        <label className="filters__item" htmlFor="audit_date_to">
          To
          <input id="audit_date_to" type="date" value={dateTo} min={dateFrom || undefined} onChange={(event) => { setDateTo(event.target.value); setOffset(0); }} />
        </label>
        <button type="submit" className="button button--primary button--small">Apply filters</button>
      </form>
      {error && (
        <div className="panel-filters">
          <FormError error={error} />
        </div>
      )}
      {loading && <p className="muted panel-filters" role="status">Loading audit history…</p>}
      {page && !loading && page.entries.length === 0 && <Empty title="No audit entries" text="No audit entries match these filters." />}
      {page && !loading && page.entries.length > 0 && (
        <>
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
                    <td>
                      <span className={`badge ${OUTCOME_BADGE[entry.outcome] ?? ""}`}>{entry.outcome}</span>
                    </td>
                    <td>{entry.target_type ? `${entry.target_type}${entry.target_id ? ` · ${entry.target_id}` : ""}` : "—"}</td>
                    <td>{entry.details ? <code>{JSON.stringify(entry.details)}</code> : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="panel-pagination">
            <span role="status">Showing {first}–{last} of {page.total}</span>
            <div className="button-row">
              <button type="button" className="button button--secondary button--small button--icon" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                <ChevronLeft aria-hidden="true" size={16} />
                Previous
              </button>
              <button type="button" className="button button--secondary button--small button--icon" disabled={offset + PAGE_SIZE >= page.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
                Next
                <ChevronRight aria-hidden="true" size={16} />
              </button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
