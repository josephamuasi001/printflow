import { ArrowLeft, ImagePlus, Trash2 } from "lucide-react";
import { useRef, useState, type ChangeEvent, type FormEvent } from "react";

import {
  changeEmployeeStatus,
  PICTURE_MAX_BYTES,
  removeEmployeePicture,
  resetEmployeePassword,
  setEmployeePicture,
  ROLE_OPTIONS,
  updateEmployee,
  type EmployeeRecord,
  type RoleName,
  type StatusAction,
} from "../../../api/employees";
import { Avatar } from "../../../components/Avatar";
import { Field, FormError, Notice, PASSWORD_HINT, SelectField, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { StatusBadges } from "./StatusBadges";

interface Props {
  record: EmployeeRecord;
  /** The signed-in admin is looking at their own account. */
  isSelf: boolean;
  explain: (error: unknown) => ErrorView;
  onUpdated: (record: EmployeeRecord) => void;
  onBack: () => void;
}

/** One employee: details, role, temporary password and account status. */
export function EmployeeDetail({ record, isSelf, explain, onUpdated, onBack }: Props) {
  return (
    <>
      <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
        <ArrowLeft aria-hidden="true" size={16} />
        All employees
      </button>

      <section className="panel">
        <div className="employee-heading">
          <Avatar name={record.full_name} photoVersion={record.photo_version} whose={record.id} className="avatar avatar--blue avatar--large" />
          <h2>
            {record.full_name}
            {isSelf && <span className="muted"> (you)</span>}
          </h2>
        </div>
        <StatusBadges record={record} />
        <dl className="details">
          <dt>Username</dt>
          <dd>{record.username}</dd>
          <dt>Role</dt>
          <dd>{record.role_label}</dd>
          <dt>Last sign-in</dt>
          <dd>{formatDateTime(record.last_login_at)}</dd>
          <dt>Added</dt>
          <dd>{formatDateTime(record.created_at)}</dd>
          {record.archived_at && (
            <>
              <dt>Deactivated</dt>
              <dd>{formatDateTime(record.archived_at)}</dd>
            </>
          )}
        </dl>
      </section>

      <PicturePanel record={record} explain={explain} onUpdated={onUpdated} />
      <DetailsForm key={record.id} record={record} isSelf={isSelf} explain={explain} onUpdated={onUpdated} />
      {isSelf ? (
        <section className="panel">
          <h2>Password</h2>
          <p className="muted">To change your own password, use My account.</p>
        </section>
      ) : (
        record.is_active && <ResetPasswordForm record={record} explain={explain} onUpdated={onUpdated} />
      )}
      <StatusPanel record={record} isSelf={isSelf} explain={explain} onUpdated={onUpdated} />
    </>
  );
}

interface SectionProps {
  record: EmployeeRecord;
  explain: (error: unknown) => ErrorView;
  onUpdated: (record: EmployeeRecord) => void;
}

function DetailsForm({ record, isSelf, explain, onUpdated }: SectionProps & { isSelf: boolean }) {
  const [fullName, setFullName] = useState(record.full_name);
  const [role, setRole] = useState<RoleName>(record.role);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const nameChanged = fullName.trim() !== record.full_name;
  const roleChanged = role !== record.role;
  const losingOwnAdmin = isSelf && record.role === "admin" && role !== "admin";

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const updated = await updateEmployee(record.id, {
        ...(nameChanged ? { full_name: fullName } : {}),
        ...(roleChanged ? { role } : {}),
      });
      setBusy(false);
      setMessage("Changes saved.");
      onUpdated(updated);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Name and role</h2>
      {message && <Notice>{message}</Notice>}
      <form onSubmit={submit} noValidate>
        <Field id="edit_full_name" label="Full name" value={fullName} onChange={setFullName} autoComplete="off" maxLength={100} />
        <SelectField
          id="edit_role"
          label="Role"
          value={role}
          options={ROLE_OPTIONS}
          onChange={setRole}
          hint="A new role applies to the employee's very next action; they do not need to sign in again."
        />
        {losingOwnAdmin && (
          <p className="warning" role="alert">
            You are removing your own Owner/Admin role. You will lose access to Employees and the other administration
            sections as soon as you save.
          </p>
        )}
        <FormError error={error} />
        <button type="submit" className="button" disabled={busy || (!nameChanged && !roleChanged)}>
          {busy ? "Saving…" : "Save changes"}
        </button>
      </form>
    </section>
  );
}

function ResetPasswordForm({ record, explain, onUpdated }: SectionProps) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setMessage(null);
    if (password !== confirm) {
      setError({ message: "The two temporary passwords do not match.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await resetEmployeePassword(record.id, password);
      setPassword("");
      setConfirm("");
      setBusy(false);
      setMessage(
        `Temporary password set. ${record.full_name} was signed out everywhere and must choose a new password at their next sign-in.`,
      );
      onUpdated(updated);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Reset password</h2>
      <p className="muted">
        For an employee who forgot their password. They are signed out everywhere at once, any lock is cleared, and
        they must choose their own password after signing in with the temporary one.
      </p>
      {message && <Notice>{message}</Notice>}
      <form onSubmit={submit} noValidate>
        <Field id="reset_temporary_password" label="Temporary password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
        <Field id="reset_temporary_confirm" label="Confirm temporary password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        <FormError error={error} />
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Saving…" : "Set temporary password"}
        </button>
      </form>
    </section>
  );
}

const STATUS_MESSAGES: Record<StatusAction, string> = {
  deactivate: "Account deactivated. The employee was signed out everywhere and cannot sign in.",
  reactivate: "Account reactivated. The employee can sign in again with their existing password.",
  unlock: "Account unlocked. The employee can try to sign in again.",
};

function StatusPanel({ record, isSelf, explain, onUpdated }: SectionProps & { isSelf: boolean }) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: StatusAction) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const updated = await changeEmployeeStatus(record.id, action);
      setConfirming(false);
      setBusy(false);
      setMessage(STATUS_MESSAGES[action]);
      onUpdated(updated);
    } catch (caught) {
      setError(explain(caught));
      setConfirming(false);
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h2>Account status</h2>
      {message && <Notice>{message}</Notice>}

      {record.is_locked && (
        <div className="status-row">
          <p>
            Locked after too many failed sign-in attempts, until {formatDateTime(record.locked_until)}.
          </p>
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => void run("unlock")}>
            Unlock now
          </button>
        </div>
      )}

      {!record.is_active && (
        <div className="status-row">
          <p>This account is deactivated. Its history is kept.</p>
          <button type="button" className="button" disabled={busy} onClick={() => void run("reactivate")}>
            Reactivate
          </button>
        </div>
      )}

      {record.is_active && isSelf && <p className="muted">You cannot deactivate your own account.</p>}

      {record.is_active && !isSelf && !confirming && (
        <div className="status-row">
          <p>Deactivate an employee who has left. Their history is kept and the account can be reactivated later.</p>
          <button type="button" className="button button--danger" disabled={busy} onClick={() => setConfirming(true)}>
            Deactivate…
          </button>
        </div>
      )}

      {record.is_active && !isSelf && confirming && (
        <div className="confirm" role="alertdialog" aria-labelledby="confirm-deactivate">
          <p id="confirm-deactivate">
            Deactivate <strong>{record.full_name}</strong>? They are signed out immediately and cannot sign in until an
            Owner/Admin reactivates the account.
          </p>
          <div className="button-row">
            <button type="button" className="button button--danger" disabled={busy} onClick={() => void run("deactivate")}>
              {busy ? "Deactivating…" : "Yes, deactivate"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      <FormError error={error} />
    </section>
  );
}

/**
 * I2: only the Owner/Admin sets pictures (this whole screen is theirs). The
 * backend checks the file again, redraws it as a 256 × 256 square and never
 * keeps what was sent.
 */
function PicturePanel({ record, explain, onUpdated }: SectionProps) {
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(change: () => Promise<EmployeeRecord>, done: string) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      onUpdated(await change());
      setMessage(done);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  function chosen(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = ""; // the same file can be chosen again
    if (!file) return;
    setMessage(null);
    if (!/^image\/(png|jpeg)$/.test(file.type)) {
      setError({ message: "Choose a PNG or JPEG picture.", items: [] });
      return;
    }
    if (file.size > PICTURE_MAX_BYTES) {
      setError({ message: "The picture is larger than 5 MB.", items: [] });
      return;
    }
    void save(() => setEmployeePicture(record.id, file), "Picture saved.");
  }

  return (
    <section className="panel narrow">
      <h2>Picture</h2>
      <p className="muted">
        Shown on {record.full_name}&apos;s account instead of their initials. Only an Owner/Admin can change it. PNG or JPEG,
        up to 5 MB; PrintFlow keeps a small square copy, centred.
      </p>
      <FormError error={error} />
      {message && <Notice>{message}</Notice>}
      <div className="picture-actions">
        <input ref={input} type="file" accept="image/png,image/jpeg" hidden onChange={chosen} />
        <button type="button" className="button button--secondary" disabled={busy} onClick={() => input.current?.click()}>
          <ImagePlus aria-hidden="true" size={16} />
          {record.photo_version ? "Change picture" : "Add picture"}
        </button>
        {record.photo_version && (
          <button
            type="button"
            className="button button--ghost"
            disabled={busy}
            onClick={() => void save(() => removeEmployeePicture(record.id), "Picture removed. Their initials are shown again.")}
          >
            <Trash2 aria-hidden="true" size={16} />
            Remove picture
          </button>
        )}
      </div>
    </section>
  );
}
