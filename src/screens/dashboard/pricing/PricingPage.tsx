import { useCallback, useEffect, useState } from "react";

import type { Employee } from "../../../api/auth";
import { ApiError } from "../../../api/client";
import { listServices, type ServiceRecord } from "../../../api/pricing";
import { describeError, FormError, type ErrorView } from "../../../components/Form";
import { CurrentPrices } from "./CurrentPrices";
import { CostsPanel } from "./CostsPanel";
import { DraftEditor } from "./DraftEditor";
import { PriceCalculator } from "./PriceCalculator";
import { PriceListHistory } from "./PriceListHistory";
import { PricingSettingsPanel } from "./PricingSettingsPanel";
import { ServicesTab } from "./ServicesTab";

interface Props {
  currentEmployee: Employee;
  refreshMe: () => Promise<void>;
}

type Tab = "services" | "draft" | "current" | "history" | "calculator" | "costs" | "settings";

const MANAGER_TABS: { id: Tab; label: string }[] = [
  { id: "services", label: "Services" },
  { id: "draft", label: "Draft price list" },
  { id: "current", label: "Current prices" },
  { id: "history", label: "History" },
  { id: "calculator", label: "Calculator" },
  { id: "costs", label: "Direct costs" },
  { id: "settings", label: "Settings" },
];

const VIEWER_TABS: { id: Tab; label: string }[] = [
  { id: "current", label: "Price list" },
  { id: "calculator", label: "Calculator" },
];

export type Explain = (error: unknown) => ErrorView;

/**
 * Pricing (Phase 6). Owner/Admin (`pricing.manage`) maintain the services,
 * prepare a draft price list and publish it; published lists never change.
 * Cashiers (`pricing.view`) see the current price list and can try a
 * calculation. Every amount shown is calculated by the backend.
 */
export function PricingPage({ currentEmployee, refreshMe }: Props) {
  const canManage = currentEmployee.permissions.includes("pricing.manage");
  const tabs = canManage ? MANAGER_TABS : VIEWER_TABS;
  const [tab, setTab] = useState<Tab>(tabs[0].id);
  const [services, setServices] = useState<ServiceRecord[] | null>(null);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);
  const [reloadCount, setReloadCount] = useState(0);

  /** A 403 "forbidden" means the role changed meanwhile: reload "me" so the sidebar updates. */
  const explain = useCallback<Explain>(
    (error) => {
      if (error instanceof ApiError && error.status === 403 && error.code === "forbidden") void refreshMe();
      return describeError(error);
    },
    [refreshMe],
  );

  // The catalogue labels every price. Archived services are loaded too: a
  // published list may still name a service archived after it was published.
  useEffect(() => {
    const controller = new AbortController();
    listServices(true, controller.signal).then(
      (result) => {
        setServices(result);
        setLoadError(null);
      },
      (error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setLoadError(explain(error));
      },
    );
    return () => controller.abort();
  }, [reloadCount, explain]);

  const reloadServices = useCallback(() => setReloadCount((count) => count + 1), []);
  const replaceService = useCallback((record: ServiceRecord) => {
    setServices((current) => {
      if (!current) return [record];
      const exists = current.some((service) => service.id === record.id);
      return exists ? current.map((service) => (service.id === record.id ? record : service)) : [...current, record];
    });
  }, []);

  return (
    <>
      <div className="tabs" role="tablist" aria-label="Pricing">
        {tabs.map((entry) => (
          <button
            key={entry.id}
            type="button"
            role="tab"
            id={`pricing-tab-${entry.id}`}
            aria-selected={tab === entry.id}
            aria-controls="pricing-tabpanel"
            className={tab === entry.id ? "tabs__tab tabs__tab--active" : "tabs__tab"}
            onClick={() => setTab(entry.id)}
          >
            {entry.label}
          </button>
        ))}
      </div>

      <div id="pricing-tabpanel" role="tabpanel" aria-labelledby={`pricing-tab-${tab}`}>
        <FormError error={loadError} />
        {services === null && !loadError && (
          <p className="muted" role="status">
            Loading services…
          </p>
        )}
        {services !== null && (
          <>
            {tab === "services" && canManage && (
              <ServicesTab services={services} explain={explain} onSaved={replaceService} onReload={reloadServices} />
            )}
            {tab === "draft" && canManage && <DraftEditor services={services} explain={explain} />}
            {tab === "current" && <CurrentPrices services={services} canManage={canManage} explain={explain} />}
            {tab === "history" && canManage && <PriceListHistory services={services} explain={explain} />}
            {tab === "calculator" && <PriceCalculator services={services} canUseDraft={canManage} explain={explain} />}
            {tab === "costs" && canManage && <CostsPanel services={services} explain={explain} />}
            {tab === "settings" && canManage && <PricingSettingsPanel explain={explain} />}
          </>
        )}
      </div>
    </>
  );
}
