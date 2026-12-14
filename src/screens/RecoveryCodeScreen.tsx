import { useState } from "react";

import { AuthCard } from "../components/Form";

interface Props {
  code: string;
  context: "setup" | "recovered";
  onContinue: () => void;
}

/**
 * Shows a recovery code ONCE. The backend keeps only a hash, so it can never
 * be displayed again. Deliberately no "copy" button: the clipboard is shared
 * with every other program on the PC.
 */
export function RecoveryCodeScreen({ code, context, onContinue }: Props) {
  const [confirmed, setConfirmed] = useState(false);

  return (
    <AuthCard title={context === "setup" ? "Your recovery code" : "Your new recovery code"}>
      <p className="auth-card__intro">
        {context === "recovered" && "The old recovery code no longer works. "}
        If the Owner/Admin password is ever forgotten, this code restores access. Write it down now and keep it
        somewhere safe, away from this computer. <strong>It will not be shown again.</strong>
      </p>
      <p className="recovery-code" aria-label="Recovery code">
        {code}
      </p>
      <label className="checkbox">
        <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
        I have written down the recovery code
      </label>
      <button type="button" className="button button--full" disabled={!confirmed} onClick={onContinue}>
        Continue
      </button>
    </AuthCard>
  );
}
