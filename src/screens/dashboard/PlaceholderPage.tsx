import type { Section } from "../../dashboard/sections";

/** Shown for sections whose phase has not been built yet (Figma empty state). */
export function PlaceholderPage({ section }: { section: Section }) {
  const Icon = section.icon;
  return (
    <section className="panel">
      <div className="empty">
        <Icon aria-hidden="true" size={22} />
        <strong>{section.label} is coming in a later phase</strong>
        <span className="muted">This section is not built yet. It will be added in a later phase of PrintFlow.</span>
      </div>
    </section>
  );
}
