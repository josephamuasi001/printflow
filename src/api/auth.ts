/**
 * Calls to /api/v1/auth (backend/app/api/v1/auth.py). Types mirror the
 * backend's response models.
 *
 * Passwords and recovery codes are passed straight through to the request
 * body and never stored, logged or kept in state longer than the form needs.
 */

import { apiFile, apiRequest } from "./client";

export interface Employee {
  id: string;
  username: string;
  full_name: string;
  role: "admin" | "cashier" | "operator";
  role_label: string;
  /** For display decisions only; the backend checks every request itself. */
  permissions: string[];
  must_change_password: boolean;
  /** I2: changes whenever the Owner/Admin changes your picture; null = initials. */
  photo_version?: string | null;
}

export interface SessionInfo {
  /** ISO timestamps (UTC). */
  expires_at: string;
  idle_expires_at: string;
  idle_timeout_seconds: number;
}

export interface MeResponse {
  employee: Employee;
  session: SessionInfo;
}

export interface SignInResponse extends MeResponse {
  session_token: string;
}

export interface SetupResponse extends SignInResponse {
  recovery_code: string;
}

export function getSetupStatus(): Promise<{ needs_setup: boolean }> {
  return apiRequest("/api/v1/auth/setup-status");
}

/** The "Create your shop" steps; sent with the owner's account in one request. */
export interface ShopSetup {
  name: string;
  phone: string | null;
  location: string | null;
  momo_number: string | null;
  momo_name: string | null;
  order_code: string;
  /** Common service and paper names, never prices. */
  starter_catalogue: boolean;
}

export function setupOwner(body: { username: string; full_name: string; password: string; shop?: ShopSetup }): Promise<SetupResponse> {
  return apiRequest("/api/v1/auth/setup", { method: "POST", body });
}

export function login(body: { username: string; password: string }): Promise<SignInResponse> {
  return apiRequest("/api/v1/auth/login", { method: "POST", body });
}

export function logout(): Promise<void> {
  return apiRequest("/api/v1/auth/logout", { method: "POST" });
}

export function getMe(): Promise<MeResponse> {
  return apiRequest("/api/v1/auth/me");
}

export function heartbeat(): Promise<SessionInfo> {
  return apiRequest("/api/v1/auth/session/heartbeat", { method: "POST" });
}

export function changePassword(body: {
  current_password: string;
  new_password: string;
}): Promise<{ other_sessions_ended: number }> {
  return apiRequest("/api/v1/auth/password", { method: "POST", body });
}

export function recoverOwner(body: {
  username: string;
  recovery_code: string;
  new_password: string;
}): Promise<{ recovery_code: string }> {
  return apiRequest("/api/v1/auth/recover", { method: "POST", body });
}

/** I2: your own picture (set by the Owner/Admin). */
export function myPicture(): Promise<Blob> {
  return apiFile("/api/v1/auth/me/picture");
}
