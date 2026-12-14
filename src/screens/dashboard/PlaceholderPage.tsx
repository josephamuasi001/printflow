import type { Section } from "../../dashboard/sections";

/** Shown for sections whose phase has not been built yet. */
export function PlaceholderPage({ section }: { section: Section }) {
  const Icon = section.icon;
  return (
    <section className="panel placeholder">
      <Icon aria-hidden="true" size={40} className="placeholder__icon" />
      <h2>{section.label}</h2>
      <p className="muted">{section.summary}</p>
      <p>This section is not built yet. It will be added in a later phase of PrintFlow.</p>
    </section>
  );
}
