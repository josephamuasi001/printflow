import { ChevronLeft, ChevronRight, RefreshCw, Search, UserPlus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import {
  listCustomers,
  PAGE_SIZE,
  SEARCH_MAX_LENGTH,
  type CustomerPage,
  type CustomerRecord,
  type SamePhoneCustomer,
} from "../../../api/customers";
import { Empty } from "../../../components/Charts";
import { PageActions } from "../../../dashboard/PageActions";
import { initials } from "../../../dashboard/TopBar";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { CustomerDetail } from "./CustomerDetail";
import { CustomerForm } from "./CustomerForm";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
  /** Open this customer first (asked for from an order). */
  initialCustomerId?: string | null;
  onOpenOrder: (orderId: string) => void;
  onNewOrder: (customer: CustomerRecord) => void;
}

type View =
  | { kind: "list" }
  | { kind: "create" }
  | { kind: "detail"; id: string; record?: CustomerRecord; message?: string; samePhone?: SamePhoneCustomer[] };

/** Wait this long after the last keystroke before searching. */
const SEARCH_DELAY_MS = 300;

/**
 * Customer records: search, add, open, edit, archive. Every action is a call
 * to /api/v1/customers, where the backend checks the permission and the
 * rules; this screen explains the answers.
 */
export function CustomersPage({ currentEmployee, refreshMe, initialCustomerId = null, onOpenOrder, onNewOrder }: Props) {
  const canManage = currentEmployee.permissions.includes("customers.manage");
  const canViewOrders = currentEmployee.permissions.includes("orders.view_all");
  const canCreateOrders = currentEmployee.permissions.includes("orders.manage");
  const [view, setView] = useState<View>(() => (initialCustomerId ? { kind: "detail", id: initialCustomerId } : { kind: "list" }));

  // The list keeps its search, page and options while a customer is open.
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<CustomerPage | null>(null);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  const [reloadCount, setReloadCount] = useState(0);

  /**
   * A 403 "forbidden" means this employee lost the permission meanwhile (an
   * admin changed their role), so reload "me": the sidebar then hides this
   * section.
   */
  const explain = useCallback(
    (error: unknown): ErrorView => {
      if (error instanceof ApiError && error.status === 403 && error.code === "forbidden") {
        void refreshMe();
      }
      return describeError(error);
    },
    [refreshMe],
  );

  // Search shortly after typing stops, and start again from the first page.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearched(query.trim());
      setOffset(0);
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [query]);

  const onList = view.kind === "list";
  useEffect(() => {
    if (!onList) return;
    // Cancel the previous request so an older, slower answer cannot replace a newer one.
    const controller = new AbortController();
    listCustomers({ query: searched, includeArchived, offset }, controller.signal).then(
      (result) => {
        setPage(result);
        setLoadError(null);
      },
      (error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setLoadError(explain(error));
      },
    );
    return () => controller.abort();
  }, [onList, searched, includeArchived, offset, reloadCount, explain]);

  const reload = useCallback(() => setReloadCount((count) => count + 1), []);
  const openCustomer = useCallback((id: string, record?: CustomerRecord) => setView({ kind: "detail", id, record }), []);

  if (view.kind === "create") {
    return (
      <section className="panel narrow">
        <h2>Add customer</h2>
        <CustomerForm
          explain={explain}
          onSaved={(result) =>
            setView({
              kind: "detail",
              id: result.customer.id,
              record: result.customer,
              message: "Customer added.",
              samePhone: result.same_phone,
            })
          }
          onCancel={() => setView({ kind: "list" })}
        />
      </section>
    );
  }

  if (view.kind === "detail") {
    return (
      <CustomerDetail
        key={view.id}
        customerId={view.id}
        record={view.record}
        message={view.message}
        samePhone={view.samePhone}
        canManage={canManage}
        explain={explain}
        onOpenCustomer={(id) => openCustomer(id)}
        canViewOrders={canViewOrders}
        canCreateOrders={canCreateOrders}
        onOpenOrder={onOpenOrder}
        onNewOrder={onNewOrder}
        onChanged={reload}
        onBack={() => setView({ kind: "list" })}
      />
    );
  }

  const first = page && page.total > 0 ? page.offset + 1 : 0;
  const last = page ? page.offset + page.customers.length : 0;
  const pending = query.trim() !== searched;

  return (
    <>
      <PageActions>
        <button type="button" className="button button--secondary" onClick={reload}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
        {canManage && (
          <button type="button" className="button" onClick={() => setView({ kind: "create" })}>
            <UserPlus aria-hidden="true" size={16} />
            Add customer
          </button>
        )}
      </PageActions>

      <section className="panel panel--flush">
        <header className="panel__header">
          <div>
            <h2>Customer directory</h2>
            <p className="muted">{page ? (page.total === 1 ? "1 customer" : `${page.total} customers`) : "Loading…"}</p>
          </div>
          <div className="panel__header-tools">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={includeArchived}
                onChange={(event) => {
                  setIncludeArchived(event.target.checked);
                  setOffset(0);
                }}
              />
              Show archived
            </label>
            <div className="search-box">
              <Search aria-hidden="true" size={16} className="search-box__icon" />
              <label htmlFor="customer_search" className="visually-hidden">
                Search customers
              </label>
              <input
                id="customer_search"
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search customers…"
                maxLength={SEARCH_MAX_LENGTH}
                autoComplete="off"
                spellCheck={false}
                autoFocus
              />
            </div>
          </div>
        </header>

        {loadError && (
          <div className="panel__body">
            <FormError error={loadError} />
          </div>
        )}

        {page === null && !loadError && (
          <p className="muted panel__body" role="status">
            Loading customers…
          </p>
        )}

        {page !== null && page.total === 0 && (
          <Empty
            title="No customers found"
            text={
              searched
                ? "Try searching by another name or phone number."
                : canManage
                  ? "Use Add customer to create one."
                  : "Customers will appear here."
            }
          />
        )}

        {page !== null && page.total > 0 && (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Customer</th>
                    <th scope="col">Phone number</th>
                    <th scope="col">Status</th>
                    <th scope="col">Added</th>
                    <th scope="col" className="table__actions">
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {page.customers.map((record) => (
                    <tr key={record.id} className={record.is_active ? undefined : "table__row--inactive"}>
                      <td>
                        <span className="avatar-cell">
                          <span className="avatar avatar--blue" aria-hidden="true">
                            {initials(record.full_name)}
                          </span>
                          {record.full_name}
                        </span>
                      </td>
                      <td>{record.phone}</td>
                      <td>{record.is_active ? <span className="badge badge--ok">Active</span> : <span className="badge">Archived</span>}</td>
                      <td className="muted">{formatDateTime(record.created_at)}</td>
                      <td className="table__actions">
                        <button type="button" className="button button--ghost button--small" onClick={() => openCustomer(record.id, record)}>
                          View history
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="panel-pagination">
              <span role="status">{pending ? "Searching…" : `Showing ${first}–${last} of ${page.total}`}</span>
              <div className="button-row">
                <button
                  type="button"
                  className="button button--secondary button--small button--icon"
                  disabled={page.offset === 0}
                  onClick={() => setOffset(Math.max(0, page.offset - PAGE_SIZE))}
                >
                  <ChevronLeft aria-hidden="true" size={16} />
                  Previous
                </button>
                <button
                  type="button"
                  className="button button--secondary button--small button--icon"
                  disabled={last >= page.total}
                  onClick={() => setOffset(page.offset + PAGE_SIZE)}
                >
                  Next
                  <ChevronRight aria-hidden="true" size={16} />
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </>
  );
}
