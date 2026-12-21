import { useEffect, useState, type FormEvent } from "react";

import { login, type SignInResponse } from "../api/auth";
import { getShopName } from "../api/shop";
import { AuthCard, describeError, Field, FormError, Notice, type ErrorView } from "../components/Form";

interface Props {
  notice: string | null;
  initialUsername: string;
  onSignedIn: (result: SignInResponse) => void;
  onForgot: () => void;
  /** M2: choose another shop on this PC, or create a new one. */
  onSwitchShop?: () => void;
}

export function LoginScreen({ notice, initialUsername, onSignedIn, onForgot, onSwitchShop }: Props) {
  const [username, setUsername] = useState(initialUsername);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);
  const [shopName, setShopName] = useState<string | null>(null);

  // S3: say which shop this is. Signing in works the same if this fails.
  useEffect(() => {
    let active = true;
    getShopName()
      .then((name) => active && setShopName(name))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await login({ username, password }));
    } catch (caught) {
      setError(describeError(caught));
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <AuthCard title={shopName ? `Sign in to ${shopName}` : "Sign in"}>
      {notice && <Notice>{notice}</Notice>}
      <form onSubmit={submit} noValidate>
        <Field id="username" label="Username" value={username} onChange={setUsername} autoComplete="off" autoFocus={!initialUsername} maxLength={64} />
        <Field id="password" label="Password" type="password" value={password} onChange={setPassword} autoComplete="current-password" autoFocus={!!initialUsername} />
        <FormError error={error} />
        <button type="submit" className="button button--full" disabled={busy || !username || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      <button type="button" className="link-button" onClick={onForgot}>
        Owner forgot the password? Use the recovery code
      </button>
      {onSwitchShop && (
        <button type="button" className="link-button" onClick={onSwitchShop}>
          Another shop? Switch shop or create a new one
        </button>
      )}
    </AuthCard>
  );
}
