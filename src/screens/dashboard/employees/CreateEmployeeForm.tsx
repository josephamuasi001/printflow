import { useState, type FormEvent } from "react";

import { createEmployee, ROLE_OPTIONS, type EmployeeRecord, type RoleName } from "../../../api/employees";
import { Field, FormError, Notice, PASSWORD_HINT, SelectField, type ErrorView } from "../../../components/Form";

interface Props {
  explain: (error: unknown) => ErrorView;
  onCreated: (record: EmployeeRecord) => void;
  onCancel: () => void;
}

export function CreateEmployeeForm({ explain, onCreated, onCancel }: Props) {
  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [role, setRole] = useState<RoleName>("cashier");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (password !== confirm) {
      setError({ message: "The two temporary passwords do not match.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const record = await createEmployee({ username, full_name: fullName, role, temporary_password: password });
      onCreated(record);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <section className="panel narrow">
      <h2>Add employee</h2>
      <Notice>
        Choose a temporary password and give it to the employee in person. PrintFlow asks them to choose their own
        password the first time they sign in.
      </Notice>
      <form onSubmit={submit} noValidate>
        <Field id="new_full_name" label="Full name" value={fullName} onChange={setFullName} autoComplete="off" autoFocus maxLength={100} />
        <Field
          id="new_username"
          label="Username"
          value={username}
          onChange={setUsername}
          autoComplete="off"
          maxLength={32}
          hint="3-32 characters: letters, digits, dot, underscore or hyphen. Used to sign in; cannot be changed later."
        />
        <SelectField id="new_role" label="Role" value={role} options={ROLE_OPTIONS} onChange={setRole} />
        <Field id="new_temporary_password" label="Temporary password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
        <Field id="new_temporary_confirm" label="Confirm temporary password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        <FormError error={error} />
        <div className="button-row">
          <button type="submit" className="button" disabled={busy}>
            {busy ? "Adding…" : "Add employee"}
          </button>
          <button type="button" className="button button--secondary" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
