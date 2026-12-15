import { useCallback, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import { describeError, type ErrorView } from "../../../components/Form";
import { PortalServicesTab } from "./PortalServicesTab";
import { PortalSetupTab } from "./PortalSetupTab";
import { RequestsTab } from "./RequestsTab";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
  onOpenOrder: (orderId: string) => void;
}

type Tab = "requests" | "setup" | "services";

/**
 * The customer upload portal (Phase 7). Reviewers (`portal.review`: cashiers
 * and the Owner/Admin) handle customers' requests and show the QR code;
 * the Owner/Admin (`portal.manage`) turns the portal on, chooses its address
 * and decides which services customers may choose.
 */
export function PortalPage({ currentEmployee, refreshMe, onOpenOrder }: Props) {
  const permissions = currentEmployee.permissions;
  const canManage = permissions.includes("portal.manage");
  const tabs: { id: Tab; label: string }[] = [
    { id: "requests", label: "Requests" },
    { id: "setup", label: canManage ? "Set up and QR code" : "QR code" },
    ...(canManage && permissions.includes("pricing.view") ? [{ id: "services" as const, label: "Services offered" }] : []),
  ];
  const [tab, setTab] = useState<Tab>("requests");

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
        {tab === "requests" && (
          <RequestsTab
            explain={explain}
            canAccept={permissions.includes("orders.manage")}
            canAddCustomers={permissions.includes("customers.manage")}
            canSeeDocuments={permissions.includes("documents.view")}
            onOpenOrder={onOpenOrder}
          />
        )}
        {tab === "setup" && <PortalSetupTab canManage={canManage} explain={explain} />}
        {tab === "services" && canManage && <PortalServicesTab explain={explain} />}
      </div>
    </>
  );
}
