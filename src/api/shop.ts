/**
 * S1: the shop's own details (/api/v1/settings/shop). Each PrintFlow
 * installation is one shop; its owner sets these on Settings → Shop details.
 */
import { apiRequest } from "./client";

export interface ShopProfile {
  name: string | null;
  phone: string | null;
  location: string | null;
  momo_number: string | null;
  momo_name: string | null;
  receipt_footer: string | null;
  /** D2: the customer pages' colour, "#RRGGBB" (null: PrintFlow orange). */
  portal_colour: string | null;
  /** False until the owner has given the shop's name. */
  set_up: boolean;
}

export type ShopProfileInput = Omit<ShopProfile, "set_up" | "name"> & { name: string };

/** D2: ready colours for the customer pages (all dark enough for white writing). */
export const PORTAL_COLOURS: { value: string; name: string }[] = [
  { value: "#EA580C", name: "Orange" },
  { value: "#DC2626", name: "Red" },
  { value: "#DB2777", name: "Pink" },
  { value: "#7C3AED", name: "Purple" },
  { value: "#2563EB", name: "Blue" },
  { value: "#0F766E", name: "Teal" },
  { value: "#16A34A", name: "Green" },
  { value: "#1F2937", name: "Charcoal" },
];
export const DEFAULT_PORTAL_COLOUR = "#EA580C";

export const SHOP_LIMITS = { name: 80, location: 120, momo_name: 80, receipt_footer: 200, phone: 30 };

const URL = "/api/v1/settings/shop";

export function getShop(): Promise<ShopProfile> {
  return apiRequest(URL);
}

export function saveShop(profile: ShopProfileInput): Promise<ShopProfile> {
  return apiRequest(URL, { method: "PUT", body: profile });
}

/** Before sign-in: only the shop's name (null on a new installation). */
export async function getShopName(): Promise<string | null> {
  return (await apiRequest<{ name: string | null }>(`${URL}-name`)).name;
}

/** S4: the owner's getting-started list; every tick comes from the shop's real data. */
export type GettingStartedKey = "shop" | "prices" | "momo" | "staff" | "portal";

export interface GettingStarted {
  steps: { key: GettingStartedKey; done: boolean; optional: boolean }[];
  hidden: boolean;
  complete: boolean;
  /** A draft price list exists but nothing is published yet. */
  prices_drafted: boolean;
}

export function getGettingStarted(): Promise<GettingStarted> {
  return apiRequest("/api/v1/settings/getting-started");
}

export function setGettingStartedHidden(hidden: boolean): Promise<GettingStarted> {
  return apiRequest("/api/v1/settings/getting-started", { method: "PUT", body: { hidden } });
}

/** M3: where a shop copy can go (the Desktop and USB drives plugged in now). */
export interface MoveOffDestination {
  id: string;
  label: string;
}

export async function getMoveOffDestinations(): Promise<MoveOffDestination[]> {
  return (await apiRequest<{ destinations: MoveOffDestination[] }>("/api/v1/settings/move-off/destinations")).destinations;
}

export interface MoveOffResult {
  copy_path: string;
  files: number;
  bytes: number;
}

/** Make the checked copy (Owner/Admin, password and the shop's name again). */
export function makeMoveOffCopy(body: { destination: string; password: string; confirm_name: string }): Promise<MoveOffResult> {
  return apiRequest("/api/v1/settings/move-off", { method: "POST", body });
}
