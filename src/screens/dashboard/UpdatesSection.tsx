import { useEffect, useState } from "react";

import { currentVersion, findUpdate, installUpdate, type AvailableUpdate } from "../../api/updates";
import { FormError, Notice, type ErrorView } from "../../components/Form";

/** Settings → Updates (Owner/Admin): looks quietly on opening, and on request. */
export function UpdatesSection() {
  const [version, setVersion] = useState<string | null>(null);
  const [available, setAvailable] = useState<AvailableUpdate | null>(null);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let active = true;
    currentVersion().then((v) => active && setVersion(v), () => undefined);
    findUpdate({ quiet: true }).then((found) => active && found && setAvailable(found), () => undefined);
    return () => {
      active = false;
    };
  }, []);

  async function checkNow() {
    setBusy(true);
    setError(null);
    try {
      setAvailable(await findUpdate({ quiet: false }));
      setChecked(true);
    } catch (caught) {
      setError({ message: caught instanceof Error ? caught.message : String(caught), items: [] });
    } finally {
      setBusy(false);
    }
  }

  async function install() {
    if (!available) return;
    setBusy(true);
    setError(null);
    setProgress(0);
    try {
      await installUpdate(available, setProgress);
      // On Windows the installer closes PrintFlow and opens the new version.
    } catch (caught) {
      setError({
        message: "The update could not be installed. Nothing was changed; try again later.",
        items: [caught instanceof Error ? caught.message : String(caught)],
      });
      setBusy(false);
      setProgress(null);
    }
  }

  return (
    <div className="updates">
      <h3>Updates</h3>
      <p className="muted">
        This PC has PrintFlow {version ?? "…"}. Updates come from PrintFlow's download page and are checked against the
        publisher's signature before they are installed. Your shop's data stays as it is.
      </p>
      {available ? (
        <div className="update-ready" role="status">
          <p>
            <strong>PrintFlow {available.version} is available.</strong>
          </p>
          {available.notes && <p className="update-notes">{available.notes}</p>}
          {progress !== null ? (
            <p className="muted">{progress < 100 ? `Downloading… ${progress}%` : "Installing… PrintFlow will close and open again."}</p>
          ) : confirming ? (
            <div className="confirm">
              <p>
                PrintFlow closes while it updates (about a minute) and everyone is signed out. Make sure nobody is in the
                middle of an order or a payment.
              </p>
              <div className="button-row">
                <button type="button" className="button" disabled={busy} onClick={() => void install()}>
                  Update now
                </button>
                <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
                  Not now
                </button>
              </div>
            </div>
          ) : (
            <button type="button" className="button" onClick={() => setConfirming(true)}>
              Install PrintFlow {available.version}…
            </button>
          )}
        </div>
      ) : (
        <>
          {checked && !error && <Notice>PrintFlow is up to date.</Notice>}
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => void checkNow()}>
            {busy ? "Checking…" : "Check for updates"}
          </button>
        </>
      )}
      <FormError error={error} />
    </div>
  );
}
