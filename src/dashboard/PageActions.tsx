import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";

/**
 * The Figma page heading has the page's main actions on its right (a period
 * picker, "Export report", "New order"…). The layout owns the heading; a page
 * puts its actions there with <PageActions>, which renders them into the
 * heading's action area (a React portal, so they keep the page's state).
 */
const ActionsTarget = createContext<HTMLElement | null>(null);

export const PageActionsTarget = ActionsTarget.Provider;

export function PageActions({ children }: { children: ReactNode }) {
  const target = useContext(ActionsTarget);
  return target ? createPortal(children, target) : null;
}
