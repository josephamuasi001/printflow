import { useState, type FormEvent } from "react";

import { changePassword } from "../api/auth";
import { AuthCard, describeError, Field, FormError, Notice, PASSWORD_HINT, type ErrorView } from "../components/Form";

interface FormProps {
  /** True when the password was set by an administrator (temporary). */
  forced: boolean;
  /** Called with how many of the employee's OTHER sessions were ended. */
  onChanged: (otherSessionsEnded: number) => void;
}

/** The change-password form itself, used by the forced screen and My account. */
export function ChangePasswordForm({ forced, onChanged }: FormProps) {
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
      const result = await changePassword({ current_password: current, new_password: password });
      setCurrent("");
      setPassword("");
      setConfirm("");
      setBusy(false);
      onChanged(result.other_sessions_ended);
    } catch (caught) {
      setError(describeError(caught));
      setCurrent("");
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate>
      <Field id="current_password" label={forced ? "Temporary password" : "Current password"} type="password" value={current} onChange={setCurrent} autoComplete="current-password" autoFocus />
      <Field id="new_password" label="New password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
      <Field id="confirm" label="Confirm new password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
      <FormError error={error} />
      <button type="submit" className="button button--full" disabled={busy}>
        {busy ? "Saving…" : "Save new password"}
      </button>
    </form>
  );
}

interface ScreenProps {
  onChanged: () => void;
  onSignOut: () => void;
}

/**
 * Full screen shown when the backend requires a password change (the
 * password was set by an administrator). Nothing else is reachable until it
 * is done; the backend enforces that as well.
 */
export function ChangePasswordScreen({ onChanged, onSignOut }: ScreenProps) {
  return (
    <AuthCard title="Choose your own password">
      <Notice>Your password was set by an administrator. Choose a new one before continuing.</Notice>
      <ChangePasswordForm forced onChanged={() => onChanged()} />
      <button type="button" className="link-button" onClick={onSignOut}>
        Sign out
      </button>
    </AuthCard>
  );
}
