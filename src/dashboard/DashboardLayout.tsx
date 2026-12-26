import { ChevronRight, Download, Printer, QrCode, Store } from "lucide-react";
import { useEffect, useState } from "react";

import type { Employee, SessionInfo } from "../api/auth";
import type { CustomerRecord } from "../api/customers";
import { getPortalStatus } from "../api/portal";
import { findUpdate } from "../api/updates";
import { getShop, type ShopProfile } from "../api/shop";
import { CustomersPage } from "../screens/dashboard/customers/CustomersPage";
import { OrdersPage, type OrdersRequest } from "../screens/dashboard/orders/OrdersPage";
import { EmployeesPage } from "../screens/dashboard/EmployeesPage";
import { MyAccountPage } from "../screens/dashboard/MyAccountPage";
import { OverviewPage } from "../screens/dashboard/OverviewPage";
import { PlaceholderPage } from "../screens/dashboard/PlaceholderPage";
import { PaymentsPage } from "../screens/dashboard/payments/PaymentsPage";
import { PortalPage } from "../screens/dashboard/portal/PortalPage";
import { ReportsPage } from "../screens/dashboard/reports/ReportsPage";
import { PricingPage } from "../screens/dashboard/pricing/PricingPage";
import { PrintQueuePage } from "../screens/dashboard/documents/PrintQueuePage";
import { AuditPage } from "../screens/dashboard/AuditPage";
import { MoneyCheckPage } from "../screens/dashboard/money/MoneyCheckPage";
import { PrintWatchPage } from "../screens/dashboard/printWatch/PrintWatchPage";
import { BackupsPage } from "../screens/dashboard/BackupsPage";
import { SettingsPage } from "../screens/dashboard/SettingsPage";
import { PageActionsTarget } from "./PageActions";
import { Avatar } from "../components/Avatar";
import { TopBarTools } from "./TopBar";
import { canSee, GROUP_LABELS, sectionById, visibleSections, type SectionGroup, type SectionId } from "./sections";

interface Props {
  employee: Employee;
  session: SessionInfo | null;
  /** "PrintFlow 0.1.0 (development)" */
  versionLabel: string;
  refreshMe: () => Promise<void>;
  onSignOut: () => void;
  /** M2: sign out and go to Choose your shop. */
  onSwitchShop: () => void;
  /** M3: the shop's checked copy is made; the app removes the shop from this PC. */
  onMovedOff: (copyPath: string) => Promise<void>;
}

const GROUP_ORDER: SectionGroup[] = ["work", "admin", "personal"];
/** How long a newly opened page's entrance animation may run (see App.css). */
const ENTRANCE_MS = 900;

/**
 * The signed-in layout: a sidebar listing only the sections this employee's
 * role may use, and the selected section on the right.
 *
 * Hiding a section is a convenience. The backend refuses the section's API
 * calls for anyone without the permission, whatever React shows.
 */
/** The quiet update check runs once per run of PrintFlow, not on every sign-in. */
let updateCheckDone = false;

export function DashboardLayout({ employee, session, versionLabel, refreshMe, onSignOut, onSwitchShop, onMovedOff }: Props) {
  const [current, setCurrent] = useState<SectionId>("overview");
  // Opening a section (again) starts it fresh; another section can ask it to
  // start on a particular order or customer.
  const [visit, setVisit] = useState(0);
  const [ordersRequest, setOrdersRequest] = useState<OrdersRequest | null>(null);
  const [customerToOpen, setCustomerToOpen] = useState<string | null>(null);

  const [portalSetup, setPortalSetup] = useState(false);
  function open(id: SectionId, request: { orders?: OrdersRequest; customerId?: string; portalSetup?: boolean } = {}) {
    setPortalSetup(request.portalSetup ?? false);
    setOrdersRequest(request.orders ?? null);
    setCustomerToOpen(request.customerId ?? null);
    setCurrent(id);
    setVisit((count) => count + 1);
  }
  const sections = visibleSections(employee);

  // The shop's details: its name heads the sidebar for everyone (S3). An
  // owner whose shop has no name yet (an installation set up before shop
  // details existed) is reminded on every page until they add it (S1).
  const canSetUpShop = employee.permissions.includes("settings.manage");
  const [shop, setShop] = useState<ShopProfile | null>(null);
  useEffect(() => {
    let active = true;
    getShop()
      .then((profile) => active && setShop(profile))
      .catch(() => undefined); // a convenience; pages show their own errors
    return () => {
      active = false;
    };
  }, []);
  const remindShop = canSetUpShop && shop !== null && !shop.set_up && current !== "settings";

  // 0.6.0: once per run of PrintFlow, look quietly for a newer signed version
  // (owner only; no internet: nothing happens). Installing is always a choice.
  const [updateVersion, setUpdateVersion] = useState<string | null>(null);
  useEffect(() => {
    if (!canSetUpShop || updateCheckDone) return undefined;
    updateCheckDone = true;
    let active = true;
    findUpdate({ quiet: true }).then((found) => active && found && setUpdateVersion(found.version), () => undefined);
    return () => {
      active = false;
    };
  }, [canSetUpShop]);

  // P4: the Owner/Admin is told on every page when the printed QR code no
  // longer works (the PC got a new address) or the portal lost its address.
  const canManagePortal = employee.permissions.includes("portal.manage");
  const [portalAlert, setPortalAlert] = useState<string | null>(null);
  useEffect(() => {
    if (!canManagePortal) return undefined;
    let active = true;
    getPortalStatus()
      .then((status) => {
        if (!active) return;
        if (status.qr_outdated) setPortalAlert("The printed QR code no longer works: this PC got a new address on the Wi-Fi.");
        else if (status.network_public)
          setPortalAlert("Phones may be blocked: Windows treats this Wi-Fi as a Public network. Set it to Private.");
        else if (status.enabled && !status.running && status.error === "address_gone")
          setPortalAlert("Customers cannot order from their phones: this PC lost the portal's address on the Wi-Fi.");
        else setPortalAlert(null);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [canManagePortal, current]);

  // If the employee's permissions shrink while a section is open (an admin
  // changed their role), go back to the start page.
  const currentSection = sectionById(current);
  const allowed = canSee(employee, currentSection);
  useEffect(() => {
    if (!allowed) setCurrent("overview");
  }, [allowed]);

  // The page's blocks rise in only when a section opens, not on every save
  // (panels that reload would otherwise fade out and in again).
  const [entering, setEntering] = useState(true);
  // Where pages put their heading actions (see PageActions.tsx).
  const [actionsTarget, setActionsTarget] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    setEntering(true);
    const timer = window.setTimeout(() => setEntering(false), ENTRANCE_MS);
    return () => window.clearTimeout(timer);
  }, [current, visit]);

  function renderPage() {
    if (!allowed) return null;
    switch (current) {
      case "overview":
        return (
          <OverviewPage
            employee={employee}
            onOpen={(id) => open(id)}
            onOpenOrder={openOrder}
          />
        );
      case "customers":
        return (
          <CustomersPage
            key={visit}
            currentEmployee={employee}
            refreshMe={refreshMe}
            initialCustomerId={customerToOpen}
            onOpenOrder={(orderId) => open("orders", { orders: { kind: "open", orderId } })}
            onNewOrder={(customer: CustomerRecord) =>
              open("orders", { orders: { kind: "new", customer: { id: customer.id, full_name: customer.full_name, phone: customer.phone } } })
            }
          />
        );
      case "orders":
        return (
          <OrdersPage
            key={visit}
            currentEmployee={employee}
            refreshMe={refreshMe}
            request={ordersRequest}
            onOpenCustomer={(customerId) => open("customers", { customerId })}
          />
        );
      case "portal":
        return (
          <PortalPage
            key={visit}
            currentEmployee={employee}
            refreshMe={refreshMe}
            onOpenOrder={(orderId) => open("orders", { orders: { kind: "open", orderId } })}
            startOnSetup={portalSetup}
          />
        );
      case "pricing":
        return <PricingPage key={visit} currentEmployee={employee} refreshMe={refreshMe} />;
      case "payments":
        return (
          <PaymentsPage
            key={visit}
            refreshMe={refreshMe}
            onOpenOrder={(orderId) => open("orders", { orders: { kind: "open", orderId } })}
            canIssueReceipt={employee.permissions.includes("receipts.issue")}
          />
        );
      case "documents":
      case "print-queue":
        return (
          <PrintQueuePage
            key={visit}
            currentEmployee={employee}
            refreshMe={refreshMe}
            mode={current}
          />
        );
      case "employees":
        return <EmployeesPage currentEmployee={employee} refreshMe={refreshMe} />;
      case "reports":
        return <ReportsPage refreshMe={refreshMe} />;
      case "money-check":
        return <MoneyCheckPage key={visit} employee={employee} refreshMe={refreshMe} />;
      case "print-watch":
        return <PrintWatchPage key={visit} employee={employee} refreshMe={refreshMe} />;
      case "audit":
        return <AuditPage refreshMe={refreshMe} />;
      case "backups":
        return <BackupsPage refreshMe={refreshMe} />;
      case "settings":
        return <SettingsPage key={visit} refreshMe={refreshMe} onShopChanged={setShop} onMovedOff={onMovedOff} />;
      case "account":
        return <MyAccountPage employee={employee} session={session} refreshMe={refreshMe} />;
      default:
        return <PlaceholderPage section={currentSection} />;
    }
  }

  const firstName = employee.full_name.trim().split(/\s+/)[0] ?? employee.full_name;
  const heading =
    current === "overview"
      ? { kicker: "Daily overview", title: `Welcome back, ${firstName}`, subtitle: currentSection.summary }
      : { kicker: null, title: currentSection.title ?? currentSection.label, subtitle: currentSection.summary };
  const openOrder = (orderId: string) => open("orders", { orders: { kind: "open", orderId } });

  return (
    <div className="dashboard">
      <aside className="sidebar">
        <div className="sidebar__brand">
          <span className="sidebar__logo" aria-hidden="true">
            <Printer size={22} />
          </span>
          <span className="sidebar__brand-text">
            {shop?.name ? (
              <>
                <span className="sidebar__brand-name" title={shop.name}>
                  {shop.name}
                </span>
                <span className="sidebar__brand-tagline">PrintFlow</span>
              </>
            ) : (
              <>
                <span className="sidebar__brand-name">PrintFlow</span>
                <span className="sidebar__brand-tagline">Print Shop Management</span>
              </>
            )}
          </span>
        </div>
        <nav aria-label="Sections" className="sidebar__nav">
          {GROUP_ORDER.map((group) => {
            const items = sections.filter((section) => section.group === group);
            if (items.length === 0) return null;
            return (
              <div className="sidebar__group" key={group}>
                <p className="sidebar__group-label">{GROUP_LABELS[group]}</p>
                <ul>
                  {items.map((section) => {
                    const Icon = section.icon;
                    const active = section.id === current;
                    return (
                      <li key={section.id}>
                        <button
                          type="button"
                          className={active ? "sidebar__link sidebar__link--active" : "sidebar__link"}
                          aria-current={active ? "page" : undefined}
                          onClick={() => open(section.id)}
                        >
                          <Icon aria-hidden="true" size={18} className="sidebar__icon" />
                          <span className="sidebar__label">{section.label}</span>
                          {active && <ChevronRight aria-hidden="true" size={14} />}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            );
          })}
        </nav>
        <div className="sidebar__footer">
          <p className="sidebar__status">
            <span className="sidebar__status-dot" aria-hidden="true" /> Shop workspace
          </p>
          <button type="button" className="sidebar__user" onClick={() => open("account")}>
            <Avatar name={employee.full_name} photoVersion={employee.photo_version} whose="me" />
            <span className="sidebar__user-text">
              <span className="sidebar__user-name">{employee.full_name}</span>
              <span className="sidebar__user-role">{employee.role_label}</span>
            </span>
          </button>
          <p className="sidebar__version">{versionLabel}</p>
        </div>
      </aside>

      <div className="dashboard__main">
        <header className="topbar">
          <p className="topbar__crumbs">
            <span className="topbar__crumb">{GROUP_LABELS[currentSection.group]}</span>
            <ChevronRight aria-hidden="true" size={14} className="topbar__crumb-sep" />
            <span className="topbar__crumb topbar__crumb--current">{currentSection.label}</span>
          </p>
          <TopBarTools employee={employee} onOpenOrder={openOrder} onOpenAccount={() => open("account")} onSignOut={onSignOut} onSwitchShop={onSwitchShop} />
        </header>
        <main className={entering ? "dashboard__content dashboard__content--entering" : "dashboard__content"} key={current}>
          <div className="page-heading">
            <div className="page-heading__text">
              {heading.kicker && <p className="page-heading__kicker">{heading.kicker}</p>}
              <h1 className="page-heading__title">{heading.title}</h1>
              <p className="page-heading__subtitle">{heading.subtitle}</p>
            </div>
            <div className="page-heading__actions" ref={setActionsTarget} />
          </div>
          {remindShop && (
            <div className="shop-reminder" role="status">
              <Store aria-hidden="true" size={18} />
              <p>
                <strong>Set up your shop.</strong> Add your print shop's name and contacts so staff, receipts and customers see
                them.
              </p>
              <button type="button" className="button button--small" onClick={() => open("settings")}>
                Add shop details
              </button>
            </div>
          )}
          {updateVersion && current !== "settings" && (
            <div className="shop-reminder" role="status">
              <Download aria-hidden="true" size={18} />
              <p>
                <strong>PrintFlow {updateVersion} is available.</strong> Install it from Settings when nobody is in the middle
                of an order.
              </p>
              <button type="button" className="button button--small" onClick={() => open("settings")}>
                See update
              </button>
            </div>
          )}
          {portalAlert && current !== "portal" && (
            <div className="shop-reminder shop-reminder--warn" role="alert">
              <QrCode aria-hidden="true" size={18} />
              <p>
                <strong>Customer QR code.</strong> {portalAlert}
              </p>
              <button type="button" className="button button--small" onClick={() => open("portal", { portalSetup: true })}>
                Fix it
              </button>
            </div>
          )}
          <PageActionsTarget value={actionsTarget}>{renderPage()}</PageActionsTarget>
        </main>
      </div>
    </div>
  );
}
