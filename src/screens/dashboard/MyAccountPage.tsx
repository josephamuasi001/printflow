import { useState } from "react";

import type { Employee, SessionInfo } from "../../api/auth";
import { Avatar } from "../../components/Avatar";
import { Notice } from "../../components/Form";
import { formatDateTime, formatDuration } from "../../utils/format";
import { ChangePasswordForm } from "../ChangePasswordScreen";

interface Props {
  employee: Employee;
  session: SessionInfo | null;
  refreshMe: () => Promise<void>;
}

function sessionsEndedMessage(count: number): string {
  if (count === 0) return "Your password was changed.";
  const sessions = count === 1 ? "1 other session was" : `${count} other sessions were`;
  return `Your password was changed. ${sessions} signed out.`;
}

/** The signed-in employee's own details, session limits and password. */
export function MyAccountPage({ employee, session, refreshMe }: Props) {
  const [changing, setChanging] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  return (
    <>
      <section className="panel">
        <div className="employee-heading">
          <Avatar name={employee.full_name} photoVersion={employee.photo_version} whose="me" className="avatar avatar--blue avatar--large" />
          <h2>Your details</h2>
        </div>
        <dl className="details">
          <dt>Full name</dt>
          <dd>{employee.full_name}</dd>
          <dt>Username</dt>
          <dd>{employee.username}</dd>
          <dt>Role</dt>
          <dd>{employee.role_label}</dd>
        </dl>
        <p className="muted">An Owner/Admin can change your name, role or picture from the Employees section.</p>
      </section>

      {session && (
        <section className="panel">
          <h2>This session</h2>
          <dl className="details">
            <dt>Locks after</dt>
            <dd>{formatDuration(session.idle_timeout_seconds)} without activity</dd>
            <dt>Ends at the latest</dt>
            <dd>{formatDateTime(session.expires_at)}</dd>
          </dl>
        </section>
      )}

      <section className="panel">
        <h2>Password</h2>
        {message && <Notice>{message}</Notice>}
        {changing ? (
          <div className="narrow">
            <ChangePasswordForm
              forced={false}
              onChanged={(count) => {
                setChanging(false);
                setMessage(sessionsEndedMessage(count));
                void refreshMe();
              }}
            />
            <button type="button" className="link-button" onClick={() => setChanging(false)}>
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="button"
            onClick={() => {
              setMessage(null);
              setChanging(true);
            }}
          >
            Change password
          </button>
        )}
      </section>
    </>
  );
}
