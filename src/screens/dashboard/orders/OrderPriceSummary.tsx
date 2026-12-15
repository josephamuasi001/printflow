import { ArrowLeft, Printer } from "lucide-react";
import { useEffect, useState } from "react";

import { getPriceSummary, type PriceSummary } from "../../../api/orders";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatBasisPoints, formatCedisText } from "../../../utils/money";

interface Props {
  orderId: string;
  explain: (error: unknown) => ErrorView;
  onBack: () => void;
}

/**
 * What the customer may be shown or given on paper: items, quantities, rates,
 * discounts, taxes and the total. The backend leaves out staff reasons,
 * internal notes, phone numbers and staff names; this screen shows only what
 * it receives. "Print" opens the Windows print dialog (which also offers
 * "Save as PDF"): no PDF library is needed (decision 20).
 */
export function OrderPriceSummary({ orderId, explain, onBack }: Props) {
  const [summary, setSummary] = useState<PriceSummary | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [printedAt] = useState(() => new Date().toISOString());

  useEffect(() => {
    let active = true;
    getPriceSummary(orderId).then(
      (result) => active && setSummary(result),
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [orderId, explain]);

  return (
    <>
      <div className="button-row summary-actions no-print">
        <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
          <ArrowLeft aria-hidden="true" size={16} />
          Back to the order
        </button>
        {summary && (
          <button type="button" className="button button--icon" onClick={() => window.print()}>
            <Printer aria-hidden="true" size={16} />
            Print
          </button>
        )}
      </div>
      <FormError error={error} />
      {summary === null && !error && (
        <p className="muted" role="status">
          Loading the price summary…
        </p>
      )}
      {summary && (
        <section className="panel print-sheet" aria-label="Customer price summary">
          <h2>Price summary</h2>
          <dl className="details">
            <dt>Order</dt>
            <dd className="order-number">{summary.order_number}</dd>
            {summary.customer_name && (
              <>
                <dt>Customer</dt>
                <dd>{summary.customer_name}</dd>
              </>
            )}
            <dt>Status</dt>
            <dd>{summary.status_label}</dd>
            <dt>Date</dt>
            <dd>{formatDateTime(printedAt)}</dd>
          </dl>
          {!summary.is_priced && <p className="warning">Some items are not priced yet, so there is no total.</p>}
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">Item</th>
                  <th scope="col" className="table__amount">
                    Amount
                  </th>
                </tr>
              </thead>
              <tbody>
                {summary.lines.map((line) => (
                  <tr key={line.line_no}>
                    <td>{line.line_no}</td>
                    <td>
                      <strong>{line.description}</strong>
                      <span className="muted">
                        {" "}
                        · {line.copies} {line.copies === 1 ? "copy" : "copies"}
                        {line.service_name ? ` · ${line.service_name}` : ""}
                      </span>
                      {line.charges.length > 0 && (
                        <ul className="summary-charges">
                          {line.charges.map((charge, index) => (
                            <li key={index}>
                              {charge.label}: {charge.unit_price !== null && `${charge.quantity} ${charge.unit} × ${formatCedisText(charge.unit_price)} = `}
                              {formatCedisText(charge.amount)}
                            </li>
                          ))}
                        </ul>
                      )}
                    </td>
                    <td className="table__amount">{line.subtotal === null ? "Not priced" : formatCedisText(line.subtotal)}</td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr>
                  <th scope="row" colSpan={2}>
                    Subtotal
                  </th>
                  <td className="table__amount">{formatCedisText(summary.subtotal)}</td>
                </tr>
                {summary.adjustments.map((adjustment, index) => (
                  <tr key={index}>
                    <th scope="row" colSpan={2}>
                      {adjustment.label}
                    </th>
                    <td className="table__amount">{formatCedisText(adjustment.amount)}</td>
                  </tr>
                ))}
                {summary.taxes.map((tax) => (
                  <tr key={tax.name}>
                    <th scope="row" colSpan={2}>
                      {tax.name} ({formatBasisPoints(tax.rate_basis_points)})
                    </th>
                    <td className="table__amount">{formatCedisText(tax.amount)}</td>
                  </tr>
                ))}
                <tr className="table__total">
                  <th scope="row" colSpan={2}>
                    Total
                  </th>
                  <td className="table__amount">{summary.total === null ? "—" : formatCedisText(summary.total)}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
