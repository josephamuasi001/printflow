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
  BanknoteCheck,
  ChartColumn,
  CircleUser,
  ClipboardList,
  DatabaseBackup,
  FileText,
  LayoutDashboard,
  Printer,
  QrCode,
  ReceiptText,
  ScanEye,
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
  | "money-check"
  | "print-watch"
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
  /** The page heading when it differs from the sidebar label (Figma: "Order Management"). */
  title?: string;
  /** One line describing what the section is for. */
  summary: string;
  /** false = placeholder until the phase that builds it. */
  ready: boolean;
}

// Order and wording follow the Figma design (U1): the Workspace group first,
// then Business, then the employee's own account. The summary is the page
// subtitle under the title.
export const SECTIONS: readonly Section[] = [
  { id: "overview", label: "Dashboard", icon: LayoutDashboard, permission: null, group: "work", summary: "Here’s what’s happening at your print shop today.", ready: true },
  { id: "orders", label: "Orders", title: "Order Management", icon: ClipboardList, permission: "orders.view", group: "work", summary: "Review and manage incoming print requests from submission to collection.", ready: true },
  { id: "print-queue", label: "Printing", title: "Printing Workspace", icon: Printer, permission: "printing.run", group: "work", summary: "Review documents, print them through Windows and complete production.", ready: true },
  { id: "documents", label: "Documents", icon: FileText, permission: "printing.run", group: "work", summary: "Order documents, their preparation and print history.", ready: true },
  { id: "payments", label: "Payments", title: "Payment Management", icon: ReceiptText, permission: "payments.record", group: "work", summary: "Record payments received in the shop and issue receipts.", ready: true },
  { id: "customers", label: "Customers", icon: Users, permission: "customers.view", group: "work", summary: "Customer contacts and their order history.", ready: true },
  { id: "portal", label: "Customer portal", icon: QrCode, permission: "portal.qr", group: "work", summary: "Orders customers send from their phones on the shop’s Wi-Fi.", ready: true },
  { id: "pricing", label: "Pricing", icon: Tags, permission: "pricing.view", group: "work", summary: "Services, price lists and a price calculator.", ready: true },
  { id: "reports", label: "Reports & Analytics", icon: ChartColumn, permission: "reports.view", group: "admin", summary: "Monitor shop performance, profit and payment activity.", ready: true },
  { id: "money-check", label: "Money check", icon: BanknoteCheck, permission: "money.check", group: "admin", summary: "Count and accept the money staff hand over. Until then it is awaiting your check.", ready: true },
  { id: "print-watch", label: "Outside prints", icon: ScanEye, permission: "print_watch.view", group: "admin", summary: "Prints made on this PC without PrintFlow, and what they would have cost.", ready: true },
  { id: "employees", label: "Employees", icon: UserCog, permission: "employees.manage", group: "admin", summary: "Staff accounts, roles and passwords.", ready: true },
  { id: "audit", label: "Audit log", icon: ScrollText, permission: "audit.view", group: "admin", summary: "A permanent record of important actions.", ready: true },
  { id: "backups", label: "Backups", icon: DatabaseBackup, permission: "backups.manage", group: "admin", summary: "Create and restore verified local database copies.", ready: true },
  { id: "settings", label: "Settings", icon: Settings, permission: "settings.manage", group: "admin", summary: "Your print shop's name, contacts and Mobile Money number.", ready: true },
  { id: "account", label: "My account", icon: CircleUser, permission: null, group: "personal", summary: "Your details, session and password.", ready: true },
];

export const GROUP_LABELS: Record<SectionGroup, string> = {
  work: "Workspace",
  admin: "Business",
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
