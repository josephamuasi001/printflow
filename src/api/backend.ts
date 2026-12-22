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
  /** The open shop (M1): "main" or its id. */
  shopId: string;
};

/** A shop on this PC (M1/M2). Each has its own folder, staff, prices and orders. */
export interface LocalShop {
  id: string;
  /** Its name as last seen; null until it has been opened and named. */
  name: string | null;
  /** It has a database (it was started at least once). */
  setUp: boolean;
}

export interface ShopList {
  shops: LocalShop[];
  current: string;
}

/** True only on PrintFlow's first page load in this run; false after a reload. */
export function takeFirstPageLoad(): Promise<boolean> {
  return invoke<boolean>("take_first_page_load");
}

export function listShops(): Promise<ShopList> {
  return invoke<ShopList>("list_shops");
}

/** Close the open shop and start PrintFlow on another. Sign out first. */
export function openShop(shopId: string): Promise<void> {
  return invoke<void>("open_shop", { shopId });
}

/** Make a new, empty shop and open it; its first run shows Create your shop. */
export function createShop(): Promise<string> {
  return invoke<string>("create_shop");
}

/** Remember the open shop's name for the Choose your shop screen. */
export function rememberShopName(name: string): Promise<void> {
  return invoke<void>("remember_shop_name", { name });
}

export interface RecoveryBackup {
  id: string | null;
  name: string;
  kind: string;
  createdAt: string | null;
  sizeBytes: number;
  restorable: boolean;
  issue: string | null;
}

const STATUS_EVENT = "backend-status";

export function getBackendInfo(): Promise<BackendInfo> {
  return invoke<BackendInfo>("get_backend_info");
}

/** Stop the backend (if running) and start a fresh one. */
export function restartBackend(): Promise<void> {
  return invoke<void>("restart_backend");
}

/** Replace the live database with a backup staged by the authenticated API. */
export function restoreFromBackup(restoreId: string): Promise<void> {
  return invoke<void>("restore_from_backup", { restoreId });
}

export function listRecoveryBackups(): Promise<RecoveryBackup[]> {
  return invoke<RecoveryBackup[]>("list_recovery_backups");
}

/** Restore from the local recovery screen without a database session. */
export function recoverFromBackup(backupId: string): Promise<void> {
  return invoke<void>("recover_from_backup", { backupId });
}

export function onBackendStatusChange(
  handler: (status: BackendStatus) => void,
): Promise<UnlistenFn> {
  return listen<BackendStatus>(STATUS_EVENT, (event) => handler(event.payload));
}

/** M3: a shop copy found on the Desktop or a USB drive. */
export interface ShopCopy {
  path: string;
  shopName: string;
  createdAt: string;
  bytes: number;
}

export function listShopCopies(): Promise<ShopCopy[]> {
  return invoke<ShopCopy[]>("list_shop_copies");
}

/** After the checked copy was made: check it again, remove the open shop, open another shop. */
export function removeShopAfterMove(copyPath: string): Promise<void> {
  return invoke<void>("remove_shop_after_move", { copyPath });
}

/** Bring a shop in from a copy (into a new folder) and open it. */
export function bringInShop(copyPath: string): Promise<string> {
  return invoke<string>("bring_in_shop", { copyPath });
}
