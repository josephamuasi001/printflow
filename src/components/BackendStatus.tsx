import type { ConnectionState } from "../hooks/useBackendConnection";

interface Props {
  state: ConnectionState;
  onRetry: () => void;
  onRecover: () => void;
}

export function BackendStatus({ state, onRetry, onRecover }: Props) {
  switch (state.phase) {
    case "starting":
      return (
        <section className="status-card" role="status" aria-live="polite">
          <span className="status-dot status-dot--starting" aria-hidden="true" />
          <div>
            <h2>Starting PrintFlow services…</h2>
            <p>This usually takes a few seconds.</p>
          </div>
        </section>
      );

    case "connected":
      return (
        <section className="status-card" role="status" aria-live="polite">
          <span className="status-dot status-dot--ok" aria-hidden="true" />
          <div>
            <h2>Backend connected</h2>
            <p>
              Version {state.version} ({state.environment})
            </p>
          </div>
        </section>
      );

    case "failed":
      return (
        <section className="status-card status-card--error" role="alert">
          <span className="status-dot status-dot--error" aria-hidden="true" />
          <div>
            <h2>Backend unavailable</h2>
            <p>{state.reason}</p>
            {state.logDir && (
              <p className="status-card__hint">
                Details are in the log files in <code>{state.logDir}</code>
              </p>
            )}
            <button type="button" className="button" onClick={onRetry}>
              Retry
            </button>
            <button type="button" className="button button--secondary" onClick={onRecover}>
              Restore from local backup…
            </button>
          </div>
        </section>
      );
  }
}
