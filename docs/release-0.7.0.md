# PrintFlow 0.7.0: the T-series (protection against lost money and free prints)

The shop owner asked that employees cannot make printed work or money disappear. The owner's decisions:
no discounts by staff, free reprints allowed but always recorded, only the Owner/Admin cancels or deletes
orders, pen-drive walk-ins go through PrintFlow, cash checked per shift, MoMo transaction ID required and unique.
Pay-before-print stays off for walk-ins.

## What's new since 0.6.3
- **T1, Owner/Admin only:** cashiers lost `orders.cancel` and `orders.adjust` (discounts and surcharges).
  Once any file of an order has been sent to a printer, staff cannot change its copies, colour, service,
  price or remove lines (409 `printed_locks_lines`); the Owner/Admin can, with a reason (`orders.correct_printed`).
- **Portal reject:** cashiers may still turn away a portal request that is not accepted, unpaid and not printed
  (`POST /orders/{id}/reject`, `portal.review`).
- **T2, print records:** every print records its order line, pages, copies, kind (order / reprint) and, for the
  first print, the line's price at that moment. Printing a file (or part of one) again needs a reason.
- **T3, pen-drive files:** cashiers attach files to desk orders they made (`documents.attach`; removing files stays
  with `documents.manage`). A new walk-in can be built from files ("Files from this PC or pen drive"), one line per
  file, priced from the counted pages. Existing lines can be re-priced from their files.
- **T4, money:**
  - cash shifts: a person must start a shift (count the drawer) before taking cash and closes it by counting again;
    PrintFlow records expected, counted and difference. The count is blind: only the Owner/Admin sees the expected
    amount while a shift is open. The Owner/Admin can close someone else's shift, with a note;
  - Mobile Money needs a transaction ID (spaces removed, capitals), unique; bank transfers may carry a reference;
    it is printed on the receipt;
  - printer counter readings (Printing → Printer counter), compared in the report with the pages PrintFlow sent;
  - Staff report (Reports → Staff, `GET /reports/staff`, at most 366 days) and the dashboard's
    printed-but-unpaid warning.

## Database
- **0017** adds the print record columns to `print_attempts` and a trigger that fixes them once written. The table's
  older triggers are recreated from their exact saved text.
- **0018** adds `cash_shifts` and `printer_counter_readings` (both never deleted; closed shifts and readings never
  changed) and two columns to `payments` (`transaction_id`, `cash_shift_id`) with `ALTER TABLE` (payments is not
  rebuilt: other tables' triggers refer to it). A new insert trigger requires a MoMo ID and an open shift of the
  same person for cash.

Rehearsed on a read-only snapshot of a real shop database: 0016 → 0018, every row count and payment row unchanged,
every older trigger identical, integrity and foreign keys OK, and the app's startup checks passed on the result.

## Verification
- Related backend suites: 375 tests (373 passed on the full run; the 2 failures were older tests that expected
  cashiers never to upload, updated for T3 and re-run, passing); new suites for print records, pen-drive files,
  cash shifts, printer counters, the staff report and photo orientation.
- TypeScript check.
- Browser checks: T3 (walk-in from files, reprint reason) and T4 (dashboard warning, cash refused before a shift,
  blind count, MoMo ID required, shift close shows the shortage, counter reading, the Owner's staff report).
- Photos: customer photos, their portal thumbnails and employee pictures follow the phone's rotation flag
  (the 0.6.3 note saying employee pictures could appear turned was wrong; now covered by tests).

## Still to check
- On a real printer: landscape double-sided (short edge) and mixed-colour files.
- The owner should know: everyone, the Owner included, starts a cash shift before taking cash (can be relaxed
  for the Owner if wanted).
