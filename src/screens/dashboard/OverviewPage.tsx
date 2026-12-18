import type { Employee } from "../../api/auth";
import type { Section, SectionId } from "../../dashboard/sections";

interface Props {
  employee: Employee;
  /** The sections this employee can see (already filtered). */
  sections: Section[];
  onOpen: (id: SectionId) => void;
}

/**
 * Start page. The "Welcome back" heading is in the layout (U1); the daily
 * figures arrive in U2. Until then: shortcuts to this employee's sections.
 */
export function OverviewPage({ sections, onOpen }: Props) {
  const shortcuts = sections.filter((section) => section.id !== "overview");
  return (
    <>
      <h2 className="section-heading">Your sections</h2>
      <ul className="tile-grid">
        {shortcuts.map((section) => {
          const Icon = section.icon;
          return (
            <li key={section.id}>
              <button type="button" className="tile" onClick={() => onOpen(section.id)}>
                <span className="tile__icon" aria-hidden="true">
                  <Icon size={20} />
                </span>
                <span className="tile__label">{section.label}</span>
                <span className="tile__summary">{section.summary}</span>
                {!section.ready && <span className="badge">Not built yet</span>}
              </button>
            </li>
          );
        })}
      </ul>
    </>
  );
}
