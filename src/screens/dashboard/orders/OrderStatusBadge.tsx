import type { OrderStatus } from "../../../api/orders";
import { todayIso } from "../../../utils/format";

const STATUS_CLASS: Record<OrderStatus, string> = {
  received: "badge badge--info",
  in_progress: "badge badge--warn",
  ready_for_pickup: "badge badge--ok",
  collected: "badge",
  cancelled: "badge badge--error",
};

/** Text badges (never colour alone) for an order's status, urgency and lateness. */
export function OrderBadges({
  status,
  label,
  isUrgent,
  dueDate,
}: {
  status: OrderStatus;
  label: string;
  isUrgent: boolean;
  dueDate: string | null;
}) {
  const open = status === "received" || status === "in_progress" || status === "ready_for_pickup";
  // "YYYY-MM-DD" strings compare correctly as text.
  const overdue = open && dueDate !== null && dueDate < todayIso();
  return (
    <span className="badges">
      <span className={STATUS_CLASS[status]}>{label}</span>
      {isUrgent && open && <span className="badge badge--error">Urgent</span>}
      {overdue && <span className="badge badge--warn">Overdue</span>}
    </span>
  );
}
