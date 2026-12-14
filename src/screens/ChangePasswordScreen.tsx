import { useState, type FormEvent } from "react";

import { changePassword } from "../api/auth";
import { AuthCard, describeError, Field, FormError, Notice, PASSWORD_HINT, type ErrorView } from "../components/Form";

interface Props {
  /** True when the backend requires a change before anything else. */
  forced: boolean;
  onChanged: () => void;
  onCancel: () => void;
  onSignOut: () => void;
}

export function ChangePasswordScreen({ forced, onChanged, onCancel, onSignOut }: Props) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (password !== confirm) {
      setError({ message: "The two new passwords do not match.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await changePassword({ current_password: current, new_password: password });
      onChanged();
    } catch (caught) {
      setError(describeError(caught));
      setCurrent("");
      setBusy(false);
    }
  }

  return (
    <AuthCard title={forced ? "Choose your own password" : "Change password"}>
      {forced && <Notice>Your password was set by an administrator. Choose a new one before continuing.</Notice>}
      <form onSubmit={submit} noValidate>
        <Field id="current_password" label={forced ? "Temporary password" : "Current password"} type="password" value={current} onChange={setCurrent} autoComplete="current-password" autoFocus />
        <Field id="new_password" label="New password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
        <Field id="confirm" label="Confirm new password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        <FormError error={error} />
        <button type="submit" className="button button--full" disabled={busy}>
          {busy ? "Saving…" : "Save new password"}
        </button>
      </form>
      {forced ? (
        <button type="button" className="link-button" onClick={onSignOut}>
          Sign out
        </button>
      ) : (
        <button type="button" className="link-button" onClick={onCancel}>
          Cancel
        </button>
      )}
    </AuthCard>
  );
}
