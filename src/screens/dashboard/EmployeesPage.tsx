import { RefreshCw, UserPlus } from "lucide-react";

import { PageActions } from "../../dashboard/PageActions";
import { initials } from "../../dashboard/TopBar";
import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../api/auth";
import { ApiError } from "../../api/client";
import { listEmployees, type EmployeeRecord } from "../../api/employees";
import { describeError, FormError, Notice, type ErrorView } from "../../components/Form";
import { formatDateTime } from "../../utils/format";
import { CreateEmployeeForm } from "./employees/CreateEmployeeForm";
import { EmployeeDetail } from "./employees/EmployeeDetail";
import { StatusBadges } from "./employees/StatusBadges";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
}

type View = { kind: "list" } | { kind: "create" } | { kind: "detail"; id: string };

/**
 * Owner/Admin screen for staff accounts. Every action is a call to
 * /api/v1/employees, where the backend checks the permission, the
 * last-admin safeguard and the self-action rules. This screen only explains
 * the results.
 */
export function EmployeesPage({ currentEmployee, refreshMe }: Props) {
  const [employees, setEmployees] = useState<EmployeeRecord[] | null>(null);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  const [view, setView] = useState<View>({ kind: "list" });
  const [message, setMessage] = useState<string | null>(null);
  const [showInactive, setShowInactive] = useState(false);

  /**
   * Turn an error into something to display. A 403 "forbidden" means this
   * admin lost the permission meanwhile (another admin changed their role),
   * so reload "me": the sidebar then hides this section.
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

  const load = useCallback(async () => {
    try {
      setEmployees(await listEmployees());
      setLoadError(null);
    } catch (error) {
      setLoadError(explain(error));
    }
  }, [explain]);

  useEffect(() => {
    void load();
  }, [load]);

  const replace = useCallback(
    (record: EmployeeRecord) => {
      setEmployees((list) => {
        if (!list) return [record];
        return list.some((item) => item.id === record.id)
          ? list.map((item) => (item.id === record.id ? record : item))
          : [...list, record];
      });
      // Editing your own account can change your name or permissions.
      if (record.id === currentEmployee.id) void refreshMe();
    },
    [currentEmployee.id, refreshMe],
  );

  if (view.kind === "create") {
    return (
      <CreateEmployeeForm
        explain={explain}
        onCreated={(record) => {
          replace(record);
          setMessage(
            `${record.full_name} was added as ${record.role_label}. Give them the temporary password in person; ` +
              "they must choose their own password when they first sign in.",
          );
          setView({ kind: "list" });
        }}
        onCancel={() => setView({ kind: "list" })}
      />
    );
  }

  if (view.kind === "detail") {
    const record = employees?.find((item) => item.id === view.id);
    if (record) {
      return (
        <EmployeeDetail
          record={record}
          isSelf={record.id === currentEmployee.id}
          explain={explain}
          onUpdated={replace}
          onBack={() => setView({ kind: "list" })}
        />
      );
    }
  }

  const inactiveCount = employees?.filter((item) => !item.is_active).length ?? 0;
  const shown = employees?.filter((item) => showInactive || item.is_active) ?? [];

  return (
    <>
      <PageActions>
        <button type="button" className="button button--secondary" onClick={() => void load()}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh
        </button>
        <button
          type="button"
          className="button"
          onClick={() => {
            setMessage(null);
            setView({ kind: "create" });
          }}
        >
          <UserPlus aria-hidden="true" size={16} />
          Add employee
        </button>
      </PageActions>

      {message && <Notice>{message}</Notice>}
      <FormError error={loadError} />

      <section className="panel panel--flush">
        <header className="panel__header">
          <div>
            <h2>Team members</h2>
            <p className="muted">{employees ? `${shown.length} shown` : "Loading…"}</p>
          </div>
          {inactiveCount > 0 && (
            <label className="checkbox">
              <input type="checkbox" checked={showInactive} onChange={(event) => setShowInactive(event.target.checked)} />
              Show deactivated ({inactiveCount})
            </label>
          )}
        </header>
        {employees !== null && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Username</th>
                  <th scope="col">Role</th>
                  <th scope="col">Status</th>
                  <th scope="col">Last sign-in</th>
                  <th scope="col" className="table__actions">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.map((record) => (
                  <tr key={record.id} className={record.is_active ? undefined : "table__row--inactive"}>
                    <td>
                      <span className="avatar-cell">
                        <span className="avatar avatar--blue" aria-hidden="true">
                          {initials(record.full_name)}
                        </span>
                        <span>
                          {record.full_name}
                          {record.id === currentEmployee.id && <span className="muted"> (you)</span>}
                        </span>
                      </span>
                    </td>
                    <td className="muted">{record.username}</td>
                    <td>{record.role_label}</td>
                    <td>
                      <StatusBadges record={record} />
                    </td>
                    <td className="muted">{formatDateTime(record.last_login_at)}</td>
                    <td className="table__actions">
                      <button
                        type="button"
                        className="button button--ghost button--small"
                        onClick={() => {
                          setMessage(null);
                          setView({ kind: "detail", id: record.id });
                        }}
                      >
                        Manage
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
