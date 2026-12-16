import { LogOut } from "lucide-react";
import { useEffect, useState } from "react";

import type { Employee, SessionInfo } from "../api/auth";
import type { CustomerRecord } from "../api/customers";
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
import { BackupsPage } from "../screens/dashboard/BackupsPage";
import { canSee, GROUP_LABELS, sectionById, visibleSections, type SectionGroup, type SectionId } from "./sections";

interface Props {
  employee: Employee;
  session: SessionInfo | null;
  /** "PrintFlow 0.1.0 (development)" */
  versionLabel: string;
  refreshMe: () => Promise<void>;
  onSignOut: () => void;
}

const GROUP_ORDER: SectionGroup[] = ["work", "admin", "personal"];

/**
 * The signed-in layout: a sidebar listing only the sections this employee's
 * role may use, and the selected section on the right.
 *
 * Hiding a section is a convenience. The backend refuses the section's API
 * calls for anyone without the permission, whatever React shows.
 */
export function DashboardLayout({ employee, session, versionLabel, refreshMe, onSignOut }: Props) {
  const [current, setCurrent] = useState<SectionId>("overview");
  // Opening a section (again) starts it fresh; another section can ask it to
  // start on a particular order or customer.
  const [visit, setVisit] = useState(0);
  const [ordersRequest, setOrdersRequest] = useState<OrdersRequest | null>(null);
  const [customerToOpen, setCustomerToOpen] = useState<string | null>(null);

  function open(id: SectionId, request: { orders?: OrdersRequest; customerId?: string } = {}) {
    setOrdersRequest(request.orders ?? null);
    setCustomerToOpen(request.customerId ?? null);
    setCurrent(id);
    setVisit((count) => count + 1);
  }
  const sections = visibleSections(employee);

  // If the employee's permissions shrink while a section is open (an admin
  // changed their role), go back to the start page.
  const currentSection = sectionById(current);
  const allowed = canSee(employee, currentSection);
  useEffect(() => {
    if (!allowed) setCurrent("overview");
  }, [allowed]);

  function renderPage() {
    if (!allowed) return null;
    switch (current) {
      case "overview":
        return <OverviewPage employee={employee} sections={sections} onOpen={(id) => open(id)} />;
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
      case "audit":
        return <AuditPage refreshMe={refreshMe} />;
      case "backups":
        return <BackupsPage refreshMe={refreshMe} />;
      case "account":
        return <MyAccountPage employee={employee} session={session} refreshMe={refreshMe} />;
      default:
        return <PlaceholderPage section={currentSection} />;
    }
  }

  return (
    <div className="dashboard">
      <aside className="sidebar">
        <p className="sidebar__brand">PrintFlow</p>
        <nav aria-label="Sections">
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
                          <Icon aria-hidden="true" size={18} />
                          <span>{section.label}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            );
          })}
        </nav>
        <p className="sidebar__version">{versionLabel}</p>
      </aside>

      <div className="dashboard__main">
        <header className="topbar">
          <h1 className="topbar__title">{currentSection.label}</h1>
          <div className="topbar__user">
            <span>
              <strong>{employee.full_name}</strong>
              <span className="topbar__role">{employee.role_label}</span>
            </span>
            <button type="button" className="button button--secondary button--icon" onClick={onSignOut}>
              <LogOut aria-hidden="true" size={16} />
              Sign out
            </button>
          </div>
        </header>
        <div className="dashboard__content">{renderPage()}</div>
      </div>
    </div>
  );
}
