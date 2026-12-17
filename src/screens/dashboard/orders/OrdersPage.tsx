import { ChevronLeft, ChevronRight, ClipboardPlus, RefreshCw, Search } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import {
  LIMITS,
  listOrders,
  OPEN_STATUSES,
  PAGE_SIZE,
  STATUS_LABELS,
  type OrderPage,
  type OrderStatus,
  type OrderSummary,
} from "../../../api/orders";
import { listServices, type ServiceRecord } from "../../../api/pricing";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { copiesLabel, formatDate, formatDateTime, plural } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import type { CustomerChoice } from "./CustomerPicker";
import { NewOrderForm } from "./NewOrderForm";
import { OrderDetail } from "./OrderDetail";
import type { PricingContext } from "./OrderLinesEditor";
import { OrderNumberCodeSetup } from "./OrderNumberCodeSetup";
import { OrderBadges } from "./OrderStatusBadge";

/** Where another section asked this page to start. */
export type OrdersRequest = { kind: "open"; orderId: string } | { kind: "new"; customer: CustomerChoice };

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
  request?: OrdersRequest | null;
  /** Open a customer's page in the Customers section. */
  onOpenCustomer: (customerId: string) => void;
}

type View = { kind: "list" } | { kind: "create"; customer: CustomerChoice | null } | { kind: "detail"; id: string; message?: string };
type StatusFilter = "open" | "all" | OrderStatus;
/** Phase 12: orders made at the counter, sent from phones, or phone orders still to accept. */
type SourceFilter = "any" | "desk" | "portal" | "awaiting";

const SOURCE_OPTIONS: { value: SourceFilter; label: string }[] = [
  { value: "any", label: "Counter and phones" },
  { value: "desk", label: "Made at the counter" },
  { value: "portal", label: "Sent from phones" },
  { value: "awaiting", label: "Phone orders to accept" },
];

const SEARCH_DELAY_MS = 300;

function initialView(request: OrdersRequest | null | undefined): View {
  if (request?.kind === "open") return { kind: "detail", id: request.orderId };
  if (request?.kind === "new") return { kind: "create", customer: request.customer };
  return { kind: "list" };
}

/** Text for the Customer column. */
export function customerLabel(order: Pick<OrderSummary, "customer" | "walk_in_name">): string {
  if (order.customer) return order.customer.full_name + (order.customer.is_active ? "" : " (archived)");
  return order.walk_in_name ? `${order.walk_in_name} (walk-in)` : "Walk-in";
}

/**
 * Orders: the list with filters, new orders, and each order's page. What an
 * employee sees and may do comes from the backend (operators: open orders
 * only, no phone numbers, status changes only).
 */
export function OrdersPage({ currentEmployee, refreshMe, request, onOpenCustomer }: Props) {
  const permissions = currentEmployee.permissions;
  const canCreate = permissions.includes("orders.manage");
  const canSeeClosed = permissions.includes("orders.view_all");
  const canViewCustomers = permissions.includes("customers.view");
  const canAddCustomers = permissions.includes("customers.manage");
  const canSetCode = permissions.includes("settings.manage") && canCreate;
  // Prices (Phase 6): Owner/Admin and cashiers. Operators see none.
  const canSeePrices = permissions.includes("pricing.view");
  const canSeeDocuments = permissions.includes("documents.view");
  const canManageDocuments = permissions.includes("documents.manage");
  const canPrint = permissions.includes("printing.run");
  const canRecordPayments = permissions.includes("payments.record");
  const canIssueReceipts = permissions.includes("receipts.issue");

  const [view, setView] = useState<View>(() => initialView(request));
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("open");
  const [urgentOnly, setUrgentOnly] = useState(false);
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("any");
  const [sort, setSort] = useState<"newest" | "due">("newest");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<OrderPage | null>(null);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  const [reloadCount, setReloadCount] = useState(0);

  const explain = useCallback(
    (error: unknown): ErrorView => {
      if (error instanceof ApiError && error.status === 403 && error.code === "forbidden") {
        void refreshMe();
      }
      return describeError(error);
    },
    [refreshMe],
  );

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
    const statuses = statusFilter === "open" ? OPEN_STATUSES : statusFilter === "all" ? [] : [statusFilter];
    const controller = new AbortController();
    const source = sourceFilter === "any" ? undefined : sourceFilter === "desk" ? "desk" : "portal";
    const awaitingAcceptance = sourceFilter === "awaiting";
    listOrders({ query: searched, statuses, urgentOnly, source, awaitingAcceptance, sort, offset }, controller.signal).then(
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
  }, [onList, searched, statusFilter, urgentOnly, sourceFilter, sort, offset, reloadCount, explain]);

  const reload = useCallback(() => setReloadCount((count) => count + 1), []);

  // The service catalogue, to price lines (reloaded when a new order or an order page opens).
  const [services, setServices] = useState<ServiceRecord[] | null>(null);
  const [servicesError, setServicesError] = useState<ErrorView | null>(null);
  const needServices = canSeePrices && view.kind !== "list";
  useEffect(() => {
    if (!needServices) return;
    const controller = new AbortController();
    listServices(true, controller.signal).then(
      (result) => {
        setServices(result);
        setServicesError(null);
      },
      (error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setServicesError(explain(error));
      },
    );
    return () => controller.abort();
  }, [needServices, view, explain]);
  const pricing: PricingContext | undefined = canSeePrices && services ? { services, explain } : undefined;
  // Wait for the catalogue before showing forms that price lines.
  if (needServices && services === null) {
    return servicesError ? (
      <FormError error={servicesError} />
    ) : (
      <p className="muted" role="status">
        Loading services…
      </p>
    );
  }

  if (view.kind === "create") {
    return (
      <NewOrderForm
        initialCustomer={view.customer}
        canAddCustomers={canAddCustomers}
        explain={explain}
        pricing={pricing}
        onCreated={(order, priceNotice) => {
          reload();
          const created = `Order ${order.order_number} created. Write this number on the customer's slip.`;
          setView({ kind: "detail", id: order.id, message: priceNotice ? `${created} ${priceNotice}` : created });
        }}
        onCancel={() => setView({ kind: "list" })}
      />
    );
  }

  if (view.kind === "detail") {
    return (
      <OrderDetail
        key={view.id}
        orderId={view.id}
        message={view.message}
        canAddCustomers={canAddCustomers}
        explain={explain}
        onOpenCustomer={canViewCustomers ? onOpenCustomer : undefined}
        onChanged={reload}
        onBack={() => setView({ kind: "list" })}
        pricing={pricing}
        documents={canSeeDocuments ? { canManage: canManageDocuments, canPrint } : undefined}
        payments={canRecordPayments ? { canIssueReceipt: canIssueReceipts } : undefined}
      />
    );
  }

  const statusOptions: { value: StatusFilter; label: string }[] = [
    { value: "open", label: "Open orders" },
    ...(canSeeClosed ? [{ value: "all" as const, label: "All orders" }] : []),
    ...(canSeeClosed ? (Object.keys(STATUS_LABELS) as OrderStatus[]) : OPEN_STATUSES).map((status) => ({
      value: status,
      label: STATUS_LABELS[status],
    })),
  ];
  const first = page && page.total > 0 ? page.offset + 1 : 0;
  const last = page ? page.offset + page.orders.length : 0;
  const pending = query.trim() !== searched;
  const filtered = searched !== "" || urgentOnly || statusFilter !== "open" || sourceFilter !== "any";

  return (
    <>
      {canSetCode && <OrderNumberCodeSetup explain={explain} />}

      <div className="toolbar">
        <div className="search-box">
          <Search aria-hidden="true" size={16} className="search-box__icon" />
          <label htmlFor="order_search" className="visually-hidden">
            Search orders
          </label>
          <input
            id="order_search"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={canViewCustomers ? "Order number, customer name or phone" : "Order number or customer name"}
            maxLength={LIMITS.searchMax}
            autoComplete="off"
            spellCheck={false}
            autoFocus
          />
        </div>
        {canCreate && (
          <button type="button" className="button button--icon" onClick={() => setView({ kind: "create", customer: null })}>
            <ClipboardPlus aria-hidden="true" size={16} />
            New order
          </button>
        )}
        <button type="button" className="button button--secondary button--icon" onClick={reload}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
      </div>

      <div className="toolbar filters">
        <label className="filters__item" htmlFor="order_status_filter">
          Show
          <select
            id="order_status_filter"
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as StatusFilter);
              setOffset(0);
            }}
          >
            {statusOptions.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="filters__item" htmlFor="order_source_filter">
          From
          <select
            id="order_source_filter"
            value={sourceFilter}
            onChange={(event) => {
              setSourceFilter(event.target.value as SourceFilter);
              setOffset(0);
            }}
          >
            {SOURCE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="filters__item" htmlFor="order_sort">
          Sort
          <select
            id="order_sort"
            value={sort}
            onChange={(event) => {
              setSort(event.target.value as "newest" | "due");
              setOffset(0);
            }}
          >
            <option value="newest">Newest first</option>
            <option value="due">Urgent, then collection date</option>
          </select>
        </label>
        <label className="checkbox">
          <input
            id="order_urgent_only"
            type="checkbox"
            checked={urgentOnly}
            onChange={(event) => {
              setUrgentOnly(event.target.checked);
              setOffset(0);
            }}
          />
          Urgent only
        </label>
      </div>

      <FormError error={loadError} />
      {page === null && !loadError && (
        <p className="muted" role="status">
          Loading orders…
        </p>
      )}
      {page !== null && page.total === 0 && (
        <p className="muted" role="status">
          {filtered ? "No orders match these filters." : "No open orders."}
          {canCreate && !filtered && " Use New order to register one."}
        </p>
      )}

      {page !== null && page.total > 0 && (
        <>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Order number</th>
                  <th scope="col">Customer</th>
                  <th scope="col">Status</th>
                  <th scope="col">Collection</th>
                  <th scope="col">Work</th>
                  {canSeePrices && (
                    <th scope="col" className="table__amount">
                      Total
                    </th>
                  )}
                  <th scope="col">Received</th>
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {page.orders.map((order) => (
                  <tr key={order.id}>
                    <td className="order-number">{order.order_number}</td>
                    <td>{customerLabel(order)}</td>
                    <td>
                      <OrderBadges
                        status={order.status}
                        label={order.status_label}
                        isUrgent={order.is_urgent}
                        dueDate={order.due_date}
                        source={order.source}
                        awaitingAcceptance={order.awaiting_acceptance}
                      />
                    </td>
                    <td>{formatDate(order.due_date)}</td>
                    <td>
                      {plural(order.line_count, "line")}, {copiesLabel(order.total_copies)}
                    </td>
                    {canSeePrices && (
                      <td className="table__amount">
                        {order.total_pesewas != null ? formatPesewas(order.total_pesewas) : <span className="muted">Not priced</span>}
                      </td>
                    )}
                    <td>{formatDateTime(order.created_at)}</td>
                    <td className="table__actions">
                      <button type="button" className="button button--secondary button--small" onClick={() => setView({ kind: "detail", id: order.id })}>
                        Open
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="pager">
            <p className="muted" role="status">
              {pending ? "Searching…" : `Showing ${first}-${last} of ${page.total}`}
            </p>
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
    </>
  );
}
