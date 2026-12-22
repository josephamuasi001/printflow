/**
 * K1 some pages in colour: how a line's colour is described to staff.
 * The backend sends the colour pages already checked ("1, 3, 7–9") and the
 * pages per copy; this only counts them for the sentence.
 */

/** How many pages a list such as "1, 3, 7–9" names. */
export function countPages(list: string): number {
  return list.split(",").reduce((sum, part) => {
    const [first, last] = part.trim().split(/[-–]/).map((value) => Number(value));
    return sum + (last ? last - first + 1 : 1);
  }, 0);
}

interface ColourLine {
  colour_mode_label: string | null;
  colour_pages?: string | null;
  page_count?: number | null;
}

/** "Colour pages: 3, 7–9 (4 pages) · Black and white: 16 pages", or the plain colour label. */
export function colourSummary(line: ColourLine): string | null {
  if (!line.colour_pages) return line.colour_mode_label;
  const colour = countPages(line.colour_pages);
  const plural = (count: number) => `${count} ${count === 1 ? "page" : "pages"}`;
  const rest = line.page_count ? ` · Black and white: ${plural(line.page_count - colour)}` : "";
  return `Colour pages: ${line.colour_pages} (${plural(colour)})${rest}`;
}
