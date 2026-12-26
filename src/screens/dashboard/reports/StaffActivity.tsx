import { useEffect, useState } from "react";

import { getStaffReport, listReadings, listShifts, type CashShift, type CounterReading, type StaffReport } from "../../../api/cashShifts";
import { Empty } from "../../../components/Charts";
import { FormError, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { formatPesewas } from "../../../utils/money";
import { REASON_LABELS } from "../../../api/printWatch";
import { MONEY_STATE_LABELS } from "../../../api/money";

interface Props {
  dateFrom: string;
  dateTo: string;
  explain: (error: unknown) => ErrorView;
}

const ROLE_LABELS: Record<string, string> = { admin: "Owner/Admin", cashier: "Cashier", operator: "Operator" };
const COLOUR_LABELS = { black_white: "Black & white", colour: "Colour", mixed: "Some pages colour", unknown: "Colour not known" } as const;
const CALLED_OFF_LABELS = { cancelled: "Cancelled", rejected: "Rejected (portal)", deleted: "Deleted" } as const;

function signed(pesewas: number): string {
  if (pesewas === 0) return "exact";
  return pesewas < 0 ? `${formatPesewas(-pesewas)} short` : `${formatPesewas(pesewas)} over`;
}

/**
 * T4: the owner's staff report. Per person: prints and their value, free
 * reprints, money taken by method, discounts, orders called off and the
 * cash-drawer differences; then the details, printed-but-unpaid orders,
 * shifts still open and the printer counter readings.
 */
export function StaffActivity({ dateFrom, dateTo, explain }: Props) {
  const [report, setReport] = useState<StaffReport | null>(null);
  const [openShifts, setOpenShifts] = useState<CashShift[]>([]);
  const [readings, setReadings] = useState<CounterReading[]>([]);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let active = true;
    setReport(null);
    setError(null);
    Promise.all([getStaffReport(dateFrom, dateTo), listShifts(true), listReadings()]).then(
      ([staff, shifts, counters]) => {
        if (!active) return;
        setReport(staff);
        setOpenShifts(shifts);
        setReadings(counters.slice(0, 20));
      },
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [dateFrom, dateTo, explain]);

  if (error) return <FormError error={error} />;
  if (!report) return <p className="muted">Loading…</p>;

  return (
    <div className="staff-report">
      {report.printed_unpaid.length > 0 && (
        <p className="warning" role="status">
          {report.printed_unpaid.length === 1 ? "1 order was" : `${report.printed_unpaid.length} orders were`} printed but{" "}
          {report.printed_unpaid.length === 1 ? "is" : "are"} not fully paid (listed below).
        </p>
      )}

      <h3>Per person</h3>
      {report.people.length === 0 ? (
        <Empty title="No staff activity" text="No prints, payments or changes in this period." />
      ) : (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">Person</th>
                <th scope="col" className="table__amount">Prints sent</th>
                <th scope="col" className="table__amount">Pages sent</th>
                <th scope="col" className="table__amount">Value printed</th>
                <th scope="col" className="table__amount">Free reprints</th>
                <th scope="col" className="table__amount">Cash</th>
                <th scope="col" className="table__amount">MoMo</th>
                <th scope="col" className="table__amount">Other</th>
                <th scope="col" className="table__amount">Discounts</th>
                <th scope="col" className="table__amount">Called off</th>
                <th scope="col" className="table__amount">Drawer</th>
                {report.outside_prints && <th scope="col" className="table__amount">Outside prints</th>}
              </tr>
            </thead>
            <tbody>
              {report.people.map((person) => (
                <tr key={person.employee.id}>
                  <th scope="row">
                    {person.employee.full_name}
                    <span className="muted">{ROLE_LABELS[person.role] ?? person.role}</span>
                  </th>
                  <td className="table__amount">{person.print_jobs}</td>
                  <td className="table__amount">{person.pages_sent}</td>
                  <td className="table__amount">{formatPesewas(person.printed_value_pesewas)}</td>
                  <td className="table__amount">
                    {person.reprints}
                    {person.reprints > 0 && <span className="muted">{person.reprint_pages} pages</span>}
                  </td>
                  <td className="table__amount">{formatPesewas(person.cash_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(person.momo_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(person.other_pesewas)}</td>
                  <td className="table__amount">
                    {person.adjustments_added}
                    {person.adjustments_voided > 0 && <span className="muted">{person.adjustments_voided} voided</span>}
                  </td>
                  <td className="table__amount">{person.orders_cancelled + person.orders_rejected + person.orders_deleted}</td>
                  <td className="table__amount">
                    {person.shifts_closed === 0 ? "—" : signed(person.shift_difference_pesewas)}
                  </td>
                  {report.outside_prints && (
                    <td className={person.outside_prints ? "table__amount staff-report__short" : "table__amount"}>
                      {person.outside_prints ?? 0}
                      {!!person.outside_prints && <span className="muted">{formatPesewas(person.outside_value_pesewas ?? 0)}</span>}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted">
        Value printed: each line's price when its file was first sent to a printer. Free reprints are not charged and need a reason.
        {report.outside_prints && " Outside prints: prints made on this PC without PrintFlow while that person was signed in to PrintFlow (being signed in is not proof they printed)."}
      </p>

      {report.people.some((person) => person.payments > 0 || (person.handovers ?? 0) > 0) && (
        <>
          <h3>Money check</h3>
          <p className="muted">
            The money each person took in this period, by your check. Short: cash missing from the drawer plus Mobile Money or bank
            payments you did not find, in your checks made in this period.
          </p>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th scope="col">Person</th>
                  <th scope="col" className="table__amount">Checked</th>
                  <th scope="col" className="table__amount">Awaiting check</th>
                  <th scope="col" className="table__amount">Not found</th>
                  <th scope="col" className="table__amount">Hand-overs</th>
                  <th scope="col" className="table__amount">Short</th>
                </tr>
              </thead>
              <tbody>
                {report.people
                  .filter((person) => person.payments > 0 || (person.handovers ?? 0) > 0)
                  .map((person) => (
                    <tr key={person.employee.id}>
                      <th scope="row">{person.employee.full_name}</th>
                      <td className="table__amount">{formatPesewas(person.checked_pesewas ?? 0)}</td>
                      <td className="table__amount">{formatPesewas(person.awaiting_pesewas ?? 0)}</td>
                      <td className={person.not_found_pesewas ? "table__amount staff-report__short" : "table__amount"}>
                        {formatPesewas(person.not_found_pesewas ?? 0)}
                      </td>
                      <td className="table__amount">{person.handovers ?? 0}</td>
                      <td className={person.shortfall_pesewas ? "table__amount staff-report__short" : "table__amount"}>
                        {person.shortfall_pesewas ? formatPesewas(person.shortfall_pesewas) : "—"}
                        {!!person.momo_not_found_pesewas && (
                          <span className="muted">{formatPesewas(person.momo_not_found_pesewas)} MoMo / bank not found</span>
                        )}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {report.outside_prints && report.outside_prints.length > 0 && (
        <>
          <h3>Prints made outside PrintFlow</h3>
          <p className="muted">File names and explanations are on the Outside prints page.</p>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr><th scope="col">When</th><th scope="col">Printer</th><th scope="col">Signed in</th><th scope="col" className="table__amount">Pages</th><th scope="col">Colour</th><th scope="col" className="table__amount">Estimate</th><th scope="col">Explained</th></tr>
              </thead>
              <tbody>
                {report.outside_prints.map((row) => (
                  <tr key={row.print_id}>
                    <th scope="row">{formatDateTime(row.at)}</th>
                    <td>{row.printer_name}</td>
                    <td>{row.signed_in?.full_name ?? "Nobody"}</td>
                    <td className="table__amount">{row.total_pages ?? "—"}</td>
                    <td>{COLOUR_LABELS[row.colour]}</td>
                    <td className="table__amount">{formatPesewas(row.estimate_pesewas)}</td>
                    <td>{row.explanation ? REASON_LABELS[row.explanation] : <span className="badge badge--warn">Not yet</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {report.printed_unpaid.length > 0 && (
        <>
          <h3>Printed but not fully paid</h3>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr><th scope="col">Order</th><th scope="col">First printed</th><th scope="col">Printed by</th><th scope="col" className="table__amount">Total</th><th scope="col" className="table__amount">Paid</th><th scope="col" className="table__amount">Balance</th></tr>
              </thead>
              <tbody>
                {report.printed_unpaid.map((row) => (
                  <tr key={row.order_id}>
                    <th scope="row">{row.order_number}</th>
                    <td>{formatDateTime(row.first_printed_at)}</td>
                    <td>{row.printed_by.full_name}</td>
                    <td className="table__amount">{formatPesewas(row.total_pesewas)}</td>
                    <td className="table__amount">{formatPesewas(row.paid_pesewas)}</td>
                    <td className="table__amount">{row.balance_pesewas === null ? "Not priced" : formatPesewas(row.balance_pesewas)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {report.reprints.length > 0 && (
        <>
          <h3>Free reprints</h3>
          <ul className="staff-report__list">
            {report.reprints.map((row, i) => (
              <li key={`${row.order_id}-${i}`}>
                <strong>{row.order_number}</strong> · {row.pages} pages · {row.employee.full_name} · {formatDateTime(row.at)}
                <span className="muted">“{row.reason}”</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {report.momo.length > 0 && (
        <>
          <h3>Mobile Money payments</h3>
          <p className="muted">Check these transaction IDs against the shop's MoMo statement.</p>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr><th scope="col">Transaction ID</th><th scope="col">Order</th><th scope="col">Taken by</th><th scope="col">When</th><th scope="col" className="table__amount">Applied</th><th scope="col">Your check</th></tr>
              </thead>
              <tbody>
                {report.momo.map((row, i) => (
                  <tr key={`${row.transaction_id}-${i}`}>
                    <th scope="row">{row.transaction_id ?? "(none: recorded before IDs were required)"}</th>
                    <td>{row.order_number}</td>
                    <td>{row.employee.full_name}</td>
                    <td>{formatDateTime(row.at)}</td>
                    <td className="table__amount">{formatPesewas(row.applied_pesewas)}</td>
                    <td>
                      {row.money_state === "not_found" ? (
                        <span className="badge badge--error badge--small-plain">Not found</span>
                      ) : row.money_state === "checked" || !row.money_state ? (
                        <span className="badge badge--ok badge--small-plain">Checked</span>
                      ) : (
                        <span className="badge badge--warn badge--small-plain" title={MONEY_STATE_LABELS[row.money_state]}>
                          Awaiting check
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {(report.called_off.length > 0 || report.adjustments.length > 0) && (
        <>
          <h3>Orders called off and price changes</h3>
          <ul className="staff-report__list">
            {report.called_off.map((row, i) => (
              <li key={`off-${row.order_id}-${i}`}>
                <strong>{row.order_number}</strong> · {CALLED_OFF_LABELS[row.what]} by {row.employee.full_name} · {formatDateTime(row.at)}
                {row.reason && <span className="muted">“{row.reason}”</span>}
              </li>
            ))}
            {report.adjustments.map((row, i) => (
              <li key={`adj-${row.order_id}-${i}`}>
                <strong>{row.order_number}</strong> · {row.kind === "surcharge" ? "Surcharge" : "Discount"}
                {row.voided ? " voided" : " added"} by {row.employee.full_name} · {formatDateTime(row.at)}
                <span className="muted">“{row.reason}”</span>
              </li>
            ))}
          </ul>
        </>
      )}

      <h3>Cash shifts</h3>
      {report.shifts.length === 0 && openShifts.length === 0 && <p className="muted">No cash shifts in this period.</p>}
      {(report.shifts.length > 0 || openShifts.length > 0) && (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr><th scope="col">Person</th><th scope="col">Opened</th><th scope="col">Closed</th><th scope="col" className="table__amount">Expected</th><th scope="col" className="table__amount">Counted</th><th scope="col" className="table__amount">Difference</th></tr>
            </thead>
            <tbody>
              {openShifts.map((shift) => (
                <tr key={shift.id}>
                  <th scope="row">{shift.employee.full_name}</th>
                  <td>{formatDateTime(shift.opened_at)}</td>
                  <td><span className="badge badge--warn">Still open</span></td>
                  <td className="table__amount">{formatPesewas(shift.expected_pesewas)}</td>
                  <td className="table__amount">—</td>
                  <td className="table__amount">—</td>
                </tr>
              ))}
              {report.shifts.map((shift) => (
                <tr key={shift.shift_id}>
                  <th scope="row">
                    {shift.employee.full_name}
                    {shift.closed_by.id !== shift.employee.id && <span className="muted">closed by {shift.closed_by.full_name}</span>}
                  </th>
                  <td>{formatDateTime(shift.opened_at)}</td>
                  <td>
                    {formatDateTime(shift.closed_at)}
                    {shift.note && <span className="muted">“{shift.note}”</span>}
                  </td>
                  <td className="table__amount">{formatPesewas(shift.expected_pesewas)}</td>
                  <td className="table__amount">{formatPesewas(shift.counted_pesewas)}</td>
                  <td className={shift.difference_pesewas < 0 ? "table__amount staff-report__short" : "table__amount"}>
                    {signed(shift.difference_pesewas)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3>Printer counters</h3>
      {readings.length === 0 ? (
        <p className="muted">No readings yet. Staff type them in on the Print queue page (Printer counter).</p>
      ) : (
        <>
          <p className="muted">
            Printers count differently (sides, sheets or copies), so compare these over time: a counter that rises much more than
            PrintFlow sent means pages were printed another way.
          </p>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr><th scope="col">Printer</th><th scope="col">Read</th><th scope="col" className="table__amount">Counter</th><th scope="col" className="table__amount">Rose by</th><th scope="col" className="table__amount">PrintFlow sent</th><th scope="col" className="table__amount">Not from PrintFlow</th></tr>
              </thead>
              <tbody>
                {readings.map((row) => (
                  <tr key={row.id}>
                    <th scope="row">{row.printer_name}</th>
                    <td>
                      {formatDateTime(row.taken_at)}
                      <span className="muted">{row.taken_by.full_name}{row.note ? ` · “${row.note}”` : ""}</span>
                    </td>
                    <td className="table__amount">{row.reading.toLocaleString()}</td>
                    <td className="table__amount">{row.counter_went_up ?? "—"}</td>
                    <td className="table__amount">{row.pages_sent ?? "—"}</td>
                    <td className={row.unexplained !== null && row.unexplained > 0 ? "table__amount staff-report__short" : "table__amount"}>
                      {row.unexplained ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
