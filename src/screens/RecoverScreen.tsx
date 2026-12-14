import { useState, type FormEvent } from "react";

import { recoverOwner } from "../api/auth";
import { AuthCard, describeError, Field, FormError, PASSWORD_HINT, type ErrorView } from "../components/Form";

interface Props {
  onRecovered: (newCode: string) => void;
  onBack: () => void;
}

/** Owner/Admin recovery with the one-time recovery code. */
export function RecoverScreen({ onRecovered, onBack }: Props) {
  const [username, setUsername] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (password !== confirm) {
      setError({ message: "The two passwords do not match.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await recoverOwner({ username, recovery_code: code, new_password: password });
      onRecovered(result.recovery_code);
    } catch (caught) {
      setError(describeError(caught));
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Restore Owner/Admin access">
      <p className="auth-card__intro">
        Use the recovery code written down when PrintFlow was set up. It can be used once; you will get a new one.
      </p>
      <form onSubmit={submit} noValidate>
        <Field id="username" label="Owner/Admin username" value={username} onChange={setUsername} autoComplete="off" autoFocus maxLength={64} />
        <Field id="recovery_code" label="Recovery code" value={code} onChange={setCode} autoComplete="off" maxLength={64} hint="For example ABCDE-FGHJK-MNPQR-STVWX. Dashes and capitals are optional." />
        <Field id="new_password" label="New password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
        <Field id="confirm" label="Confirm new password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        <FormError error={error} />
        <button type="submit" className="button button--full" disabled={busy}>
          {busy ? "Restoring access…" : "Restore access"}
        </button>
      </form>
      <button type="button" className="link-button" onClick={onBack}>
        Back to sign in
      </button>
    </AuthCard>
  );
}
