import { useState, type FormEvent } from "react";

import { setupOwner, type SetupResponse } from "../api/auth";
import { AuthCard, describeError, Field, FormError, PASSWORD_HINT, type ErrorView } from "../components/Form";

interface Props {
  onDone: (result: SetupResponse) => void;
}

/** First run only: create the Owner/Admin account. */
export function SetupScreen({ onDone }: Props) {
  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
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
      onDone(await setupOwner({ username, full_name: fullName, password }));
    } catch (caught) {
      setError(describeError(caught));
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Set up PrintFlow">
      <p className="auth-card__intro">
        Create the Owner/Admin account. It can manage employees, settings, prices, reports and backups. You can add
        other staff after signing in.
      </p>
      <form onSubmit={submit} noValidate>
        <Field id="full_name" label="Full name" value={fullName} onChange={setFullName} autoComplete="off" autoFocus maxLength={100} />
        <Field
          id="username"
          label="Username"
          value={username}
          onChange={setUsername}
          autoComplete="off"
          maxLength={32}
          hint="3-32 characters: letters, digits, dot, underscore or hyphen."
        />
        <Field id="password" label="Password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
        <Field id="confirm" label="Confirm password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        <FormError error={error} />
        <button type="submit" className="button button--full" disabled={busy}>
          {busy ? "Creating account…" : "Create Owner/Admin account"}
        </button>
      </form>
    </AuthCard>
  );
}
