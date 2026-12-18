import { useCallback, useEffect, useState } from "react";
import { DatabaseBackup, RefreshCw } from "lucide-react";

import { createManualBackup, listBackups, stageBackupRestore, type BackupRecord } from "../../api/backups";
import { restoreFromBackup } from "../../api/backend";
import { ApiError } from "../../api/client";
import { Empty } from "../../components/Charts";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import { PageActions } from "../../dashboard/PageActions";
import { formatDateTime } from "../../utils/format";

interface Props {
  refreshMe: () => Promise<void>;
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

export function BackupsPage({ refreshMe }: Props) {
  const [backups, setBackups] = useState<BackupRecord[]>([]);
  const [selected, setSelected] = useState<BackupRecord | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [restoreStarted, setRestoreStarted] = useState(false);

  const explain = useCallback((caught: unknown): ErrorView => {
    if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
    return describeError(caught);
  }, [refreshMe]);

  const refresh = useCallback((signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    listBackups(signal)
      .then((result) => setBackups(result.backups))
      .catch((caught: unknown) => {
        if (!signal?.aborted) setError(explain(caught));
      })
      .finally(() => {
        if (!signal?.aborted) setLoading(false);
      });
  }, [explain]);

  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function createBackup() {
    setBusy(true);
    setError(null);
    try {
      await createManualBackup();
      refresh();
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  async function restore() {
    if (!selected?.id) return;
    setBusy(true);
    setError(null);
    try {
      const request = await stageBackupRestore(selected.id);
      await restoreFromBackup(request.restore_id);
      setRestoreStarted(true);
      setSelected(null);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageActions>
        <button type="button" className="button button--secondary" disabled={busy || loading} onClick={() => refresh()}>
          <RefreshCw aria-hidden="true" size={16} />
          Refresh list
        </button>
        <button type="button" className="button button--primary" disabled={busy} onClick={() => void createBackup()}>
          <DatabaseBackup aria-hidden="true" size={16} />
          {busy ? "Working…" : "Create backup now"}
        </button>
      </PageActions>
      <section className="panel">
        <h2>Backups and restore</h2>
        <p className="muted">
          PrintFlow makes a daily backup the first time it starts each day. You can also create one now. Backups are retained until you remove them outside PrintFlow.
        </p>
        <p className="muted">
          Each backup is checked when created and checked again before restore. Restoring first creates a safety backup and preserves the previous database in quarantine. You may need to sign in again after restore.
        </p>
        {restoreStarted && <p className="notice" role="status">Restore started. PrintFlow is reconnecting to the restored database.</p>}
        <FormError error={error} />
        {loading && <p className="muted" role="status">Loading backups…</p>}
      </section>

      {selected && (
        <section className="panel" aria-labelledby="restore-confirm-title" aria-describedby="restore-confirm-description">
          <h2 id="restore-confirm-title">Confirm database restore</h2>
          <p id="restore-confirm-description">
            Restore <strong>{selected.name}</strong>? This replaces the current database with the selected snapshot. PrintFlow will preserve a safety copy first and restart the backend.
          </p>
          <div className="toolbar">
            <button type="button" className="button button--danger" disabled={busy} onClick={() => void restore()}>
              {busy ? "Restoring…" : "Restore this backup"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
          </div>
        </section>
      )}

      {backups.length > 0 && !loading && (
        <section className="panel">
          <h2>Available backups</h2>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead><tr><th scope="col">Created</th><th scope="col">Type</th><th scope="col">File</th><th scope="col">Size</th><th scope="col">Status</th><th scope="col">Action</th></tr></thead>
              <tbody>
                {backups.map((backup, index) => (
                  <tr key={`${backup.id ?? backup.name}-${index}`}>
                    <td>{backup.created_at ? formatDateTime(backup.created_at) : "Unknown"}</td>
                    <td>{KIND_LABELS[backup.kind] ?? backup.kind}</td>
                    <td>{backup.name}</td>
                    <td>{formatSize(backup.size_bytes)}</td>
                    <td>{backup.restorable ? "Verified at creation" : backup.issue ?? "Unavailable"}</td>
                    <td>
                      <button
                        type="button"
                        className="button button--secondary button--small"
                        disabled={!backup.restorable || busy}
                        onClick={() => { setRestoreStarted(false); setSelected(backup); }}
                      >
                        Restore…
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {!loading && backups.length === 0 && !error && (
        <section className="panel">
          <Empty title="No backups yet" text="PrintFlow makes one the first time it starts each day, or choose Create backup now." />
        </section>
      )}
    </>
  );
}
