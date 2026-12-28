/**
 * Calls to /api/v1/online (backend/app/api/v1/online.py), W-series.
 *
 * `portal.qr`: the status, link and QR code. `settings.manage`
 * (Owner/Admin): turn online ordering on or off, test or live, the shop's
 * online address and the Cloudflare tunnel token. The token is write-only:
 * it is sent once and never comes back (status says only whether one is
 * saved). Never kept in the browser.
 */

import { apiFile, apiRequest } from "./client";

export type OnlineMode = "test" | "live";
export type TunnelState = "off" | "starting" | "connected" | "retrying" | "failed";

export interface OnlineStatus {
  enabled: boolean;
  mode: OnlineMode;
  hostname: string | null;
  port: number;
  has_token: boolean;
  listening: boolean;
  listen_error: string | null;
  tunnel_state: TunnelState;
  tunnel_problem: string | null;
  tunnel_restarts: number;
  program_found: boolean;
  /** The address customers use now (null while there is none). */
  url: string | null;
}

export const TUNNEL_PROBLEMS: Record<string, string> = {
  cloudflared_missing: "The tunnel program (cloudflared) is missing from this installation. Reinstall PrintFlow.",
  token_missing: "Paste the tunnel token from Cloudflare below to go live.",
  token_unreadable:
    "The saved tunnel token cannot be read on this PC (it was saved by another Windows user or on another PC). Paste it again.",
  token_refused: "Cloudflare refused the tunnel token. Copy it again from the Cloudflare dashboard and paste it below.",
  stopped: "The tunnel stopped (no internet, or the PC was asleep). PrintFlow keeps trying to connect again.",
};

const BASE = "/api/v1/online";

export function getOnlineStatus(): Promise<OnlineStatus> {
  return apiRequest(`${BASE}/status`);
}

export function getOnlineQrSvg(): Promise<Blob> {
  return apiFile(`${BASE}/qr.svg`);
}

export function saveOnlineSettings(body: {
  enabled: boolean;
  mode: OnlineMode;
  hostname: string | null;
  /** The port the online portal listens on (127.0.0.1 only); left out to keep it. */
  port?: number;
}): Promise<OnlineStatus> {
  return apiRequest(`${BASE}/settings`, { method: "PUT", body });
}

export function saveTunnelToken(token: string): Promise<OnlineStatus> {
  return apiRequest(`${BASE}/token`, { method: "PUT", body: { token } });
}

export function removeTunnelToken(): Promise<OnlineStatus> {
  return apiRequest(`${BASE}/token`, { method: "DELETE" });
}

export function restartTunnel(): Promise<OnlineStatus> {
  return apiRequest(`${BASE}/restart`, { method: "POST" });
}
