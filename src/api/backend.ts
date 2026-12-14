/**
 * Bridge to the Tauri side (src-tauri/src/backend/mod.rs).
 *
 * Tauri owns the backend process. React only asks Tauri for its status and
 * connection details, and listens for status changes.
 */

import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

/** Mirrors the Rust `BackendStatus` enum. */
export type BackendStatus =
  | { state: "starting" }
  | { state: "ready"; port: number }
  | { state: "failed"; reason: string }
  | { state: "stopped" };

/** Mirrors the Rust `BackendInfo` struct. `token` is only set when ready. */
export type BackendInfo = BackendStatus & {
  token: string | null;
  logDir: string;
};

const STATUS_EVENT = "backend-status";

export function getBackendInfo(): Promise<BackendInfo> {
  return invoke<BackendInfo>("get_backend_info");
}

/** Stop the backend (if running) and start a fresh one. */
export function restartBackend(): Promise<void> {
  return invoke<void>("restart_backend");
}

export function onBackendStatusChange(
  handler: (status: BackendStatus) => void,
): Promise<UnlistenFn> {
  return listen<BackendStatus>(STATUS_EVENT, (event) => handler(event.payload));
}
