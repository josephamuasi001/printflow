import type { EmployeeRecord } from "../../../api/employees";

/** Text badges (not colour alone) for an employee's account state. */
export function StatusBadges({ record }: { record: EmployeeRecord }) {
  return (
    <span className="badges">
      {record.is_active ? <span className="badge badge--ok">Active</span> : <span className="badge">Deactivated</span>}
      {record.is_locked && <span className="badge badge--error">Locked</span>}
      {record.is_active && record.must_change_password && <span className="badge badge--warn">Temporary password</span>}
    </span>
  );
}
