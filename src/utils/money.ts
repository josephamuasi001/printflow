/**
 * Showing money. Display only: the frontend never calculates prices.
 *
 * Amounts arrive from the backend as whole pesewas (integers, exact) and are
 * shown in Ghana cedis: 150 -> "GH₵1.50", 123456789 -> "GH₵1,234,567.89".
 * The conversion uses integer arithmetic on the pesewas, never floats.
 * Amounts the user types are sent to the backend as text, unchanged.
 */

const PESEWAS_PER_CEDI = 100;

export function formatPesewas(pesewas: number | null | undefined): string {
  if (pesewas === null || pesewas === undefined || !Number.isSafeInteger(pesewas)) return "—";
  const sign = pesewas < 0 ? "-" : "";
  const absolute = Math.abs(pesewas);
  const cedis = Math.floor(absolute / PESEWAS_PER_CEDI);
  const rest = absolute % PESEWAS_PER_CEDI;
  const grouped = String(cedis).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}GH₵${grouped}.${String(rest).padStart(2, "0")}`;
}

/**
 * An amount the backend sent as text in cedis ("1234.50", "-7.00"), shown as
 * "GH₵1,234.50" / "-GH₵7.00". Text handling only, no arithmetic.
 */
export function formatCedisText(amount: string | null | undefined): string {
  if (amount === null || amount === undefined) return "—";
  const match = /^(-?)(\d+)\.(\d{2})$/.exec(amount);
  if (!match) return amount;
  const [, sign, cedis, rest] = match;
  return `${sign}GH₵${cedis.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${rest}`;
}

/** Basis points as a percentage: 1000 -> "10 %", 1250 -> "12.5 %". */
export function formatBasisPoints(basisPoints: number): string {
  const whole = Math.floor(basisPoints / 100);
  const fraction = basisPoints % 100;
  const text = fraction === 0 ? String(whole) : `${whole}.${String(fraction).padStart(2, "0")}`.replace(/0$/, "");
  return `${text} %`;
}

/** A custom paper size as "500 × 700 mm" (display only). */
export function formatMm(widthMm: number, heightMm: number): string {
  return `${widthMm} × ${heightMm} mm`;
}
