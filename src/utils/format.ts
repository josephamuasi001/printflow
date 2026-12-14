/** Display helpers. Timestamps from the backend are ISO strings in UTC. */

/** Local date and time, e.g. "14 Dec 2026, 16:05". "—" for no value. */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** "15 minutes", "1 minute", "90 seconds". */
export function formatDuration(seconds: number): string {
  if (seconds % 60 === 0) {
    const minutes = seconds / 60;
    return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  }
  return `${seconds} seconds`;
}

/** Today's date on this PC as "YYYY-MM-DD" (Ghana uses UTC all year, like the backend). */
export function todayIso(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/** A calendar date "YYYY-MM-DD" as e.g. "20 Dec 2026" (no time zone shift). "—" for none. */
export function formatDate(isoDate: string | null | undefined): string {
  if (!isoDate) return "—";
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  if (!match) return "—";
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return date.toLocaleDateString(undefined, { dateStyle: "medium" });
}

/** "1 line", "3 lines". */
export function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** "1 copy", "3 copies". */
export function copiesLabel(count: number): string {
  return count === 1 ? "1 copy" : `${count.toLocaleString()} copies`;
}
