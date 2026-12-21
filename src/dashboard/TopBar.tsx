import { ArrowLeftRight, Bell, CheckCircle2, ChevronDown, CircleUser, Inbox, LogOut, Search } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import type { Employee } from "../api/auth";
import { listOrders, type OrderSummary } from "../api/orders";

/**
 * The Figma top bar's right-hand side (UI revamp U4): order search, the bell
 * and the user menu. Read-only, built on GET /orders, so each employee only
 * finds and hears about the orders they may already see (operators: open
 * orders only, no phone search). Nothing is kept in browser storage.
 */

const SEARCH_DELAY_MS = 250;
const BELL_REFRESH_MS = 60_000;
const BELL_ITEMS = 6;

type Popover = "search" | "bell" | "user" | null;

function customerName(order: OrderSummary): string {
  return order.customer?.full_name ?? order.walk_in_name ?? "Walk-in";
}

/** Closes the open popover on a click outside `ref` or on Escape. */
function useDismiss(ref: React.RefObject<HTMLElement | null>, open: boolean, close: () => void) {
  useEffect(() => {
    if (!open) return;
    const onPointer = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) close();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [ref, open, close]);
}

export function TopBarTools({
  employee,
  onOpenOrder,
  onOpenAccount,
  onSignOut,
  onSwitchShop,
}: {
  employee: Employee;
  onOpenOrder: (orderId: string) => void;
  onOpenAccount: () => void;
  onSignOut: () => void;
  /** M2: sign out and choose another shop on this PC. */
  onSwitchShop: () => void;
}) {
  const [popover, setPopover] = useState<Popover>(null);
  const canSeeOrders = employee.permissions.includes("orders.view");
  const close = () => setPopover(null);
  const openOrder = (id: string) => {
    close();
    onOpenOrder(id);
  };
  return (
    <div className="topbar__tools">
      {canSeeOrders && <OrderSearch open={popover === "search"} setOpen={(open) => setPopover(open ? "search" : null)} onOpenOrder={openOrder} />}
      {canSeeOrders && <NotificationBell open={popover === "bell"} toggle={() => setPopover(popover === "bell" ? null : "bell")} close={close} onOpenOrder={openOrder} />}
      <UserMenu
        employee={employee}
        open={popover === "user"}
        toggle={() => setPopover(popover === "user" ? null : "user")}
        close={close}
        onOpenAccount={() => {
          close();
          onOpenAccount();
        }}
        onSignOut={onSignOut}
        onSwitchShop={onSwitchShop}
      />
    </div>
  );
}

// --- search --------------------------------------------------------------------------------------------

function OrderSearch({ open, setOpen, onOpenOrder }: { open: boolean; setOpen: (open: boolean) => void; onOpenOrder: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<OrderSummary[] | null>(null);
  const [failed, setFailed] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useDismiss(box, open, () => setOpen(false));

  useEffect(() => {
    const text = query.trim();
    if (!text) {
      setResults(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      listOrders({ query: text, statuses: [], limit: 5 }, controller.signal)
        .then((page) => {
          setResults(page.orders);
          setFailed(false);
        })
        .catch((error: unknown) => {
          if (!(error instanceof DOMException && error.name === "AbortError")) setFailed(true);
        });
    }, SEARCH_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  return (
    <div className="topbar-search" ref={box}>
      <label className="topbar-search__box">
        <Search size={17} aria-hidden="true" />
        <span className="visually-hidden">Search orders</span>
        <input
          type="search"
          placeholder="Search orders…"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onFocus={() => query.trim() && setOpen(true)}
        />
      </label>
      {open && query.trim() && (
        <div className="popover popover--search" role="listbox" aria-label="Matching orders">
          {failed && <p className="popover__empty">Search is not available right now.</p>}
          {!failed && results === null && <p className="popover__empty">Searching…</p>}
          {!failed && results?.length === 0 && <p className="popover__empty">No matching orders.</p>}
          {!failed &&
            results?.map((order) => (
              <button key={order.id} type="button" role="option" aria-selected="false" className="popover__item" onClick={() => {
                setQuery("");
                onOpenOrder(order.id);
              }}>
                <Inbox size={16} aria-hidden="true" />
                <span className="popover__text">
                  <strong>{order.order_number}</strong> · {customerName(order)}
                  <span className="popover__detail">{order.status_label}</span>
                </span>
              </button>
            ))}
        </div>
      )}
    </div>
  );
}

// --- bell ------------------------------------------------------------------------------------------------

interface Notice {
  key: string;
  orderId: string;
  title: string;
  detail: string;
  icon: ReactNode;
}

function NotificationBell({ open, toggle, close, onOpenOrder }: { open: boolean; toggle: () => void; close: () => void; onOpenOrder: (id: string) => void }) {
  const [notices, setNotices] = useState<Notice[] | null>(null);
  const [seen, setSeen] = useState<Set<string>>(new Set());
  const box = useRef<HTMLDivElement>(null);
  useDismiss(box, open, close);

  useEffect(() => {
    let active = true;
    const load = () =>
      Promise.all([
        listOrders({ awaitingAcceptance: true, statuses: [], limit: BELL_ITEMS }),
        listOrders({ statuses: ["ready_for_pickup"], limit: BELL_ITEMS }),
      ])
        .then(([waiting, ready]) => {
          if (!active) return;
          setNotices([
            ...waiting.orders.map((order) => ({
              key: `a-${order.id}`,
              orderId: order.id,
              title: "Phone order waiting for acceptance",
              detail: `${order.order_number} · ${customerName(order)}`,
              icon: <Inbox size={16} aria-hidden="true" />,
            })),
            ...ready.orders.map((order) => ({
              key: `r-${order.id}`,
              orderId: order.id,
              title: "Ready for pickup",
              detail: `${order.order_number} · ${customerName(order)}`,
              icon: <CheckCircle2 size={16} aria-hidden="true" />,
            })),
          ]);
        })
        .catch(() => active && setNotices((current) => current ?? []));
    void load();
    const timer = window.setInterval(() => void load(), BELL_REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  const unseen = (notices ?? []).filter((notice) => !seen.has(notice.key)).length;
  return (
    <div className="topbar-menu" ref={box}>
      <button
        type="button"
        className="icon-button"
        aria-label={unseen ? `Notifications, ${unseen} new` : "Notifications"}
        aria-expanded={open}
        onClick={() => {
          if (!open) setSeen(new Set((notices ?? []).map((notice) => notice.key)));
          toggle();
        }}
      >
        <Bell size={19} aria-hidden="true" />
        {unseen > 0 && <span className="icon-button__dot" aria-hidden="true" />}
      </button>
      {open && (
        <div className="popover popover--bell">
          <p className="popover__title">Notifications</p>
          {notices === null && <p className="popover__empty">Loading…</p>}
          {notices?.length === 0 && <p className="popover__empty">Nothing needs attention right now.</p>}
          {notices?.map((notice) => (
            <button key={notice.key} type="button" className="popover__item" onClick={() => onOpenOrder(notice.orderId)}>
              {notice.icon}
              <span className="popover__text">
                <strong>{notice.title}</strong>
                <span className="popover__detail">{notice.detail}</span>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// --- user menu ---------------------------------------------------------------------------------------------

/** "Kofi Mensah" -> "KM" (shown in the round avatar). */
export function initials(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

function UserMenu({
  employee,
  open,
  toggle,
  close,
  onOpenAccount,
  onSignOut,
  onSwitchShop,
}: {
  employee: Employee;
  open: boolean;
  toggle: () => void;
  close: () => void;
  onOpenAccount: () => void;
  onSignOut: () => void;
  onSwitchShop: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  useDismiss(box, open, close);
  return (
    <div className="topbar-menu topbar-menu--user" ref={box}>
      <button type="button" className="topbar__user" aria-expanded={open} aria-label={`${employee.full_name} menu`} onClick={toggle}>
        <span className="avatar avatar--blue" aria-hidden="true">
          {initials(employee.full_name)}
        </span>
        <span className="topbar__who">
          <strong>{employee.full_name}</strong>
          <span className="topbar__role">{employee.role_label}</span>
        </span>
        <ChevronDown size={15} aria-hidden="true" className="topbar__chevron" />
      </button>
      {open && (
        <div className="popover popover--user">
          <button type="button" className="popover__item" onClick={onOpenAccount}>
            <CircleUser size={16} aria-hidden="true" /> My account
          </button>
          <button type="button" className="popover__item" onClick={onSwitchShop}>
            <ArrowLeftRight size={16} aria-hidden="true" /> Switch shop
          </button>
          <button type="button" className="popover__item" onClick={onSignOut}>
            <LogOut size={16} aria-hidden="true" /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}
