import { useEffect, useRef } from "react";

import { isConvertingOffice, listDocuments, officeProgram, priceFromChoices } from "../../../api/documents";
import type { Order } from "../../../api/orders";

const OPEN = new Set(["received", "in_progress", "ready_for_pickup"]);
const POLL_MS = 4000;

/**
 * R2: when PrintFlow has converted a customer's Word, Excel or PowerPoint
 * file and counted its pages, its line is priced from the customer's portal
 * choices straight away, by the employee who has the order open (the order
 * history always names who priced a line). Runs only for employees who may
 * price, only for lines without a price, once per file; while a file is
 * still converting it looks again every few seconds. A line that already
 * has a price is never changed (the backend refuses that too).
 */
export function useAutoPricing(order: Order | null, enabled: boolean, onPriced: (message: string) => void): void {
  const tried = useRef(new Set<string>());
  const unpriced = (order?.lines ?? [])
    .filter((line) => line.removed_at === null && line.price === null)
    .map((line) => line.id)
    .join(",");
  const orderId = order?.id ?? null;
  const open = order ? OPEN.has(order.status) : false;

  useEffect(() => {
    if (!enabled || !orderId || !open || unpriced === "") return undefined;
    const waitingLines = new Set(unpriced.split(","));
    let active = true;
    let timer: number | undefined;

    async function check() {
      let files;
      try {
        files = await listDocuments(orderId!);
      } catch {
        return; // the file list shows its own error
      }
      if (!active) return;
      const office = files.filter(
        (file) => officeProgram(file) !== null && !file.removed && file.order_line_id !== null && waitingLines.has(file.order_line_id),
      );
      const messages: string[] = [];
      for (const file of office) {
        if (file.prepared_at === null || tried.current.has(file.id)) continue;
        tried.current.add(file.id);
        try {
          const result = await priceFromChoices(file.id);
          if (result.pricing === "priced") messages.push(`${file.name}: ${result.message}`);
        } catch {
          // Not allowed or not possible: the line stays for staff to price.
        }
      }
      if (!active) return;
      if (messages.length > 0) onPriced(messages.join(" "));
      else if (office.some(isConvertingOffice)) timer = window.setTimeout(() => void check(), POLL_MS);
    }

    void check();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [enabled, orderId, open, unpriced, onPriced]);
}
