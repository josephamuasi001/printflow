import type { OrderSource, OrderStatus } from "../../../api/orders";
import { todayIso } from "../../../utils/format";

const STATUS_CLASS: Record<OrderStatus, string> = {
  received: "badge badge--info",
  in_progress: "badge badge--warn",
  ready_for_pickup: "badge badge--ok",
  collected: "badge",
  cancelled: "badge badge--error",
};

/**
 * Text badges (never colour alone) for an order's status, urgency and
 * lateness, and (Phase 12) whether a customer sent it from their phone and
 * still waits for the shop to accept it.
 */
export function OrderBadges({
  status,
  label,
  isUrgent,
  dueDate,
  source,
  awaitingAcceptance = false,
  deleted = false,
}: {
  status: OrderStatus;
  label: string;
  isUrgent: boolean;
  dueDate: string | null;
  source?: OrderSource;
  awaitingAcceptance?: boolean;
  /** C2: shown only in the Owner's "Show deleted orders" list. */
  deleted?: boolean;
}) {
  const open = status === "received" || status === "in_progress" || status === "ready_for_pickup";
  // "YYYY-MM-DD" strings compare correctly as text.
  const overdue = open && dueDate !== null && dueDate < todayIso();
  return (
    <span className="badges">
      {deleted && <span className="badge badge--error">Deleted</span>}
      <span className={STATUS_CLASS[status]}>{label}</span>
      {awaitingAcceptance && <span className="badge badge--warn">Needs acceptance</span>}
      {source === "portal" && !awaitingAcceptance && <span className="badge">Phone order</span>}
      {isUrgent && open && <span className="badge badge--error">Urgent</span>}
      {overdue && <span className="badge badge--warn">Overdue</span>}
    </span>
  );
}
