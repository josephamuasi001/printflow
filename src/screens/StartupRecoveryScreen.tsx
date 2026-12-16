import { useEffect, useState } from "react";

import { listRecoveryBackups, recoverFromBackup, type RecoveryBackup } from "../api/backend";
import { formatDateTime } from "../utils/format";

interface Props {
  reason: string;
  onRetry: () => void;
  onBack: () => void;
}

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const KIND_LABELS: Record<string, string> = {
  daily: "Daily",
  manual: "Manual",
  "pre-migration": "Before database update",
  "before-restore": "Before restore",
};

export function StartupRecoveryScreen({ reason, onRetry, onBack }: Props) {
  const [backups, setBackups] = useState<RecoveryBackup[]>([]);
  const [selected, setSelected] = useState<RecoveryBackup | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [started, setStarted] = useState(false);

  useEffect(() => {
    let active = true;
    listRecoveryBackups()
      .then((items) => {
        if (active) setBackups(items);
      })
      .catch((caught: unknown) => {
        if (active) setError(caught instanceof Error ? caught.message : String(caught));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  async function restore() {
    if (!selected?.id) return;
    setBusy(true);
    setError(null);
    try {
      await recoverFromBackup(selected.id);
      setStarted(true);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="startup-recovery-title">
      <h2 id="startup-recovery-title">Restore PrintFlow from a local backup</h2>
      <p className="warning" role="status">
        The backend could not start: {reason}
      </p>
      <p>
        Staff sign-in is unavailable while the database cannot open. This recovery runs locally in the PrintFlow desktop app.
        Anyone with access to this Windows account can use local recovery.
      </p>
      <p className="muted">
        The chosen backup is checksum- and database-verified before use. PrintFlow preserves the current database files in a quarantine folder.
      </p>
      {loading && <p className="muted" role="status">Finding local backups…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {!loading && (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr><th scope="col">Created</th><th scope="col">Type</th><th scope="col">File</th><th scope="col">Size</th><th scope="col">Status</th><th scope="col">Select</th></tr>
            </thead>
            <tbody>
              {backups.map((backup, index) => (
                <tr key={`${backup.id ?? backup.name}-${index}`}>
                  <td>{backup.createdAt ? formatDateTime(backup.createdAt) : "Unknown"}</td>
                  <td>{KIND_LABELS[backup.kind] ?? backup.kind}</td>
                  <td>{backup.name}</td>
                  <td>{formatSize(backup.sizeBytes)}</td>
                  <td>{backup.restorable ? "Will verify before restore" : backup.issue ?? "Unavailable"}</td>
                  <td>
                    <button
                      type="button"
                      className="button button--secondary button--small"
                      disabled={!backup.restorable || busy}
                      onClick={() => setSelected(backup)}
                    >
                      Restore…
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!loading && backups.length === 0 && !error && <p className="muted">No local backups are available.</p>}

      {selected && !started && (
        <div className="panel" aria-labelledby="startup-restore-confirm-title">
          <h3 id="startup-restore-confirm-title">Confirm restore</h3>
          <p>
            Replace the current PrintFlow database with <strong>{selected.name}</strong>? This can remove records created after that backup.
          </p>
          <div className="toolbar">
            <button type="button" className="button button--danger" disabled={busy} onClick={() => void restore()}>
              {busy ? "Verifying and restoring…" : "Verify and restore"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
          </div>
        </div>
      )}
      {started && <p className="notice" role="status">Restore was applied. PrintFlow is starting the backend again.</p>}
      <div className="toolbar">
        <button type="button" className="button button--secondary" disabled={busy} onClick={onRetry}>Retry startup</button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onBack}>Back</button>
      </div>
    </section>
  );
}
