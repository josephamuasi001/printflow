import { useCallback, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import { describeError, type ErrorView } from "../../../components/Form";
import { OnlineOrderingTab } from "./OnlineOrderingTab";
import { PhoneOrdersTab } from "./PhoneOrdersTab";
import { PortalOrderingTab } from "./PortalOrderingTab";
import { PortalSetupTab } from "./PortalSetupTab";
import { RequestsTab } from "./RequestsTab";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
  onOpenOrder: (orderId: string) => void;
  /** P4: open straight on the QR code tab (from the "printed QR code" warning). */
  startOnSetup?: boolean;
}

type Tab = "orders" | "requests" | "setup" | "ordering" | "online";

/**
 * The customer upload portal (Phase 7; orders since Phase 12). Customers on
 * the shop's Wi-Fi send files from their phones; since Phase 12 each one
 * arrives as an order (Received, waiting for acceptance). Reviewers
 * (`portal.review`: cashiers and the Owner/Admin) see those orders and show
 * the QR code; the Owner/Admin (`portal.manage`) turns the portal on, chooses
 * its address, the printing service customers order with and the shop's
 * MoMo details. "Earlier requests" holds requests sent before Phase 12.
 * Operators (`portal.qr` without `portal.review`) see only the QR code.
 * W-series: "Online ordering" (customers anywhere, through Cloudflare): the
 * Owner/Admin (`settings.manage`) sets it up; others see the link and QR code.
 */
export function PortalPage({ currentEmployee, refreshMe, onOpenOrder, startOnSetup = false }: Props) {
  const permissions = currentEmployee.permissions;
  const canManage = permissions.includes("portal.manage");
  const canReview = permissions.includes("portal.review");
  const tabs: { id: Tab; label: string }[] = [
    ...(canReview
      ? [
          { id: "orders" as const, label: "Phone orders" },
          { id: "requests" as const, label: "Earlier requests" },
        ]
      : []),
    { id: "setup", label: canManage ? "Set up and QR code" : "QR code" },
    ...(canManage && permissions.includes("pricing.view") ? [{ id: "ordering" as const, label: "Ordering and payments" }] : []),
    // W-series: ordering from anywhere (Owner/Admin sets it up; others see the link).
    { id: "online", label: "Online ordering" },
  ];
  const [tab, setTab] = useState<Tab>(startOnSetup || !canReview ? "setup" : "orders");

  const explain = useCallback(
    (error: unknown): ErrorView => {
      if (error instanceof ApiError && error.status === 403 && error.code === "forbidden") void refreshMe();
      return describeError(error);
    },
    [refreshMe],
  );

  return (
    <>
      <div className="tabs" role="tablist" aria-label="Customer portal">
        {tabs.map((entry) => (
          <button
            key={entry.id}
            type="button"
            role="tab"
            id={`portal-tab-${entry.id}`}
            aria-selected={tab === entry.id}
            aria-controls="portal-tabpanel"
            className={tab === entry.id ? "tabs__tab tabs__tab--active" : "tabs__tab"}
            onClick={() => setTab(entry.id)}
          >
            {entry.label}
          </button>
        ))}
      </div>
      <div id="portal-tabpanel" role="tabpanel" aria-labelledby={`portal-tab-${tab}`}>
        {tab === "orders" && canReview && (
          <PhoneOrdersTab explain={explain} canSeePrices={permissions.includes("pricing.view")} onOpenOrder={onOpenOrder} />
        )}
        {tab === "requests" && canReview && (
          <RequestsTab
            explain={explain}
            canAccept={permissions.includes("orders.manage")}
            canAddCustomers={permissions.includes("customers.manage")}
            canSeeDocuments={permissions.includes("documents.view")}
            onOpenOrder={onOpenOrder}
          />
        )}
        {tab === "setup" && <PortalSetupTab canManage={canManage} explain={explain} />}
        {tab === "ordering" && canManage && <PortalOrderingTab explain={explain} />}
        {tab === "online" && <OnlineOrderingTab canManage={permissions.includes("settings.manage")} explain={explain} />}
      </div>
    </>
  );
}
