/**
 * The dashboard's sections and which permission each one needs.
 *
 * This list decides only what the sidebar SHOWS. The backend enforces every
 * permission on every request on its own (backend/app/auth/roles.py is the
 * single source of truth). If someone forced a hidden section open, its API
 * calls would still be refused with 403.
 *
 * Permission names must match `Permission` in backend/app/auth/roles.py.
 * Sections with `ready: false` show a placeholder until their phase is built.
 */

import {
  ChartColumn,
  CircleUser,
  ClipboardList,
  DatabaseBackup,
  FileText,
  LayoutDashboard,
  Printer,
  QrCode,
  ReceiptText,
  ScrollText,
  Settings,
  Tags,
  UserCog,
  Users,
  type LucideIcon,
} from "lucide-react";

import type { Employee } from "../api/auth";

export type SectionId =
  | "overview"
  | "customers"
  | "orders"
  | "payments"
  | "documents"
  | "portal"
  | "print-queue"
  | "pricing"
  | "reports"
  | "employees"
  | "audit"
  | "backups"
  | "settings"
  | "account";

export type SectionGroup = "work" | "admin" | "personal";

export interface Section {
  id: SectionId;
  label: string;
  icon: LucideIcon;
  /** null = every signed-in employee. */
  permission: string | null;
  group: SectionGroup;
  /** One line describing what the section is for. */
  summary: string;
  /** false = placeholder until the phase that builds it. */
  ready: boolean;
}

export const SECTIONS: readonly Section[] = [
  { id: "overview", label: "Dashboard", icon: LayoutDashboard, permission: null, group: "work", summary: "Start page.", ready: true },
  { id: "customers", label: "Customers", icon: Users, permission: "customers.view", group: "work", summary: "Customer records.", ready: true },
  { id: "orders", label: "Orders", icon: ClipboardList, permission: "orders.view", group: "work", summary: "Customer orders and their progress.", ready: true },
  { id: "portal", label: "Customer portal", icon: QrCode, permission: "portal.review", group: "work", summary: "Files customers send from their phones on the shop's Wi-Fi.", ready: true },
  { id: "pricing", label: "Pricing", icon: Tags, permission: "pricing.view", group: "work", summary: "Services, price lists and a price calculator.", ready: true },
  { id: "payments", label: "Payments & receipts", icon: ReceiptText, permission: "payments.record", group: "work", summary: "Record payments and issue receipts.", ready: false },
  { id: "documents", label: "Documents", icon: FileText, permission: "documents.manage", group: "work", summary: "Documents to be printed. Until printing arrives (Phase 8), each order's files are on the order itself: Orders, then open the order.", ready: false },
  { id: "print-queue", label: "Print queue", icon: Printer, permission: "print_queue.manage", group: "work", summary: "Jobs waiting to be printed.", ready: false },
  { id: "reports", label: "Reports", icon: ChartColumn, permission: "reports.view", group: "admin", summary: "Business reports.", ready: false },
  { id: "employees", label: "Employees", icon: UserCog, permission: "employees.manage", group: "admin", summary: "Accounts, roles and passwords for staff.", ready: true },
  { id: "audit", label: "Audit log", icon: ScrollText, permission: "audit.view", group: "admin", summary: "A permanent record of important actions.", ready: false },
  { id: "backups", label: "Backups", icon: DatabaseBackup, permission: "backups.manage", group: "admin", summary: "Copies of the PrintFlow data.", ready: false },
  { id: "settings", label: "Settings", icon: Settings, permission: "settings.manage", group: "admin", summary: "Shop details and preferences.", ready: false },
  { id: "account", label: "My account", icon: CircleUser, permission: null, group: "personal", summary: "Your details, session and password.", ready: true },
];

export const GROUP_LABELS: Record<SectionGroup, string> = {
  work: "Work",
  admin: "Administration",
  personal: "Account",
};

export function canSee(employee: Employee, section: Section): boolean {
  return section.permission === null || employee.permissions.includes(section.permission);
}

export function visibleSections(employee: Employee): Section[] {
  return SECTIONS.filter((section) => canSee(employee, section));
}

export function sectionById(id: SectionId): Section {
  const section = SECTIONS.find((candidate) => candidate.id === id);
  if (!section) throw new Error(`Unknown section ${id}`);
  return section;
}
