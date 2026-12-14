import type { Employee } from "../../api/auth";
import type { Section, SectionId } from "../../dashboard/sections";

interface Props {
  employee: Employee;
  /** The sections this employee can see (already filtered). */
  sections: Section[];
  onOpen: (id: SectionId) => void;
}

/**
 * Start page. It shows only facts PrintFlow already has: who is signed in
 * and which sections they can use. Business figures arrive with the phases
 * that record them.
 */
export function OverviewPage({ employee, sections, onOpen }: Props) {
  const shortcuts = sections.filter((section) => section.id !== "overview");
  return (
    <>
      <section className="panel">
        <h2>Welcome, {employee.full_name}</h2>
        <p className="muted">
          Signed in as <strong>{employee.username}</strong> ({employee.role_label}).
        </p>
      </section>

      <h2 className="section-heading">Your sections</h2>
      <ul className="tile-grid">
        {shortcuts.map((section) => {
          const Icon = section.icon;
          return (
            <li key={section.id}>
              <button type="button" className="tile" onClick={() => onOpen(section.id)}>
                <Icon aria-hidden="true" size={22} className="tile__icon" />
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
