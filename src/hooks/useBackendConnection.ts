/**
 * Tracks whether React can talk to the backend.
 *
 * "connected" means more than "Tauri says ready": React itself has made an
 * authenticated request and got an answer. That proves the token, CORS and
 * the Content Security Policy all work end to end.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { getBackendInfo, onBackendStatusChange, restartBackend } from "../api/backend";
import { clearConnection, setConnection } from "../api/client";
import { getHealth } from "../api/health";

export type ConnectionState =
  | { phase: "starting" }
  | { phase: "connected"; version: string; environment: string }
  | { phase: "failed"; reason: string; logDir: string | null };

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function useBackendConnection(): { state: ConnectionState; retry: () => void } {
  const [state, setState] = useState<ConnectionState>({ phase: "starting" });
  // Status events can arrive quickly one after another. Each sync gets a
  // number, and only the newest one may update the screen.
  const latestSync = useRef(0);

  const sync = useCallback(async () => {
    const syncId = ++latestSync.current;
    const isCurrent = () => syncId === latestSync.current;

    try {
      const info = await getBackendInfo();
      if (!isCurrent()) return;

      if (info.state === "ready" && info.token) {
        setConnection(info.port, info.token);
        try {
          const health = await getHealth();
          if (isCurrent()) {
            setState({ phase: "connected", version: health.version, environment: health.environment });
          }
        } catch (error) {
          if (isCurrent()) {
            clearConnection();
            setState({
              phase: "failed",
              reason: `The backend is running but the app could not reach it: ${errorMessage(error)}`,
              logDir: info.logDir,
            });
          }
        }
      } else if (info.state === "failed") {
        clearConnection();
        setState({ phase: "failed", reason: info.reason, logDir: info.logDir });
      } else {
        clearConnection();
        setState({ phase: "starting" });
      }
    } catch (error) {
      // invoke() itself failed, e.g. the page was opened outside PrintFlow.
      if (isCurrent()) {
        clearConnection();
        setState({ phase: "failed", reason: `Could not contact the desktop shell: ${errorMessage(error)}`, logDir: null });
      }
    }
  }, []);

  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | undefined;

    // Subscribe first, then read the current status, so a change that
    // happens in between is not missed.
    onBackendStatusChange(() => void sync())
      .then((stop) => {
        if (disposed) {
          stop();
          return;
        }
        unlisten = stop;
        void sync();
      })
      .catch(() => void sync());

    return () => {
      disposed = true;
      latestSync.current++; // ignore any sync still in flight
      unlisten?.();
    };
  }, [sync]);

  const retry = useCallback(() => {
    clearConnection();
    setState({ phase: "starting" });
    restartBackend().catch((error: unknown) =>
      setState({ phase: "failed", reason: `Could not restart the backend: ${errorMessage(error)}`, logDir: null }),
    );
  }, []);

  return { state, retry };
}
