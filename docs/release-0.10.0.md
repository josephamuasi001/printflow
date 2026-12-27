# PrintFlow 0.10.0: the A-series (the admin money check)

The owner's correction to the T4 cash shifts: the money staff take should stay unconfirmed until the Owner/Admin
has compared it with what the employee hands over, and only the Owner/Admin accepts the day's sales. The price
still shows and the customer can still collect; only the Owner/Admin can confirm that the money tallies.

The owner's decisions: the admin's own payments count as checked at once; after a hand-over the person takes no
more cash until the check (Mobile Money and bank transfers still allowed); shortfalls are recorded only (no "owed"
balance); payments from before the update count as already checked. The cashier types no count; the admin counts
alone, ticks Mobile Money and bank payments found or not found, and accepts with a note for any difference.

## What's new since 0.9.0
- **A1, the backend:** a hand-over holds a person's open cash shift (with the cash expected: float + cash taken
  after change) and their Mobile Money and bank payments since the last hand-over. The admin's check records the
  cash counted, the difference, the Mobile Money / bank not found and a note, once, and closes the shift. A
  payment is *checked*, *not found*, *awaiting check* or *not handed over*. Staff can no longer close their own
  shift; the Owner/Admin closes only their own. New permissions `money.hand_over` (cashier, Owner/Admin) and
  `money.check` (Owner/Admin). Six routes under `/money`.
- **A2, the cashier's screens:** **Hand over my money** replaces "Close shift" for staff, with a confirmation and a
  waiting state (no cash amounts shown: a blind count, as in T4); cash is refused after a hand-over with a plain
  explanation. Orders read **Paid – awaiting admin check**; each payment carries a check badge.
- **A3, the Owner/Admin's screens:** Business → **Money check**: hand-overs waiting (with the cash expected),
  the count, Found / Not found for each Mobile Money and bank payment, the note; *Still with staff* with **Hand
  over for them**; the day's view with each person's money by state, the hand-overs and their results, **Day
  accepted**, and the day's unexplained outside prints for information. Dashboard line; a Money check table and a
  check column for Mobile Money in the staff report; revenue checked / awaiting / not found on the Reports page and
  in its CSV.

## Database
- **0021** adds `money_check_start` (when the check began: one row), `money_handovers`, `money_handover_payments`,
  `money_self_checks`, `money_checks` and `money_check_items` (new tables only; no table is changed). Every new table
  refuses changes and deletions. Triggers also refuse: a hand-over of someone else's or a closed shift, or with a
  wrong float; a payment of someone else's, or an admin's own, in a hand-over; a check by the person whose money it
  is, or whose difference is not counted − expected; a check item that is cash or not in that hand-over; and cash
  recorded into a handed-over shift. The new triggers are part of the startup protected-trigger check.

Rehearsed for this release on a read-only snapshot of the real shop database (backup API, `mode=ro`): 0020 → 0021,
row counts and order rows unchanged, older triggers word for word, integrity and foreign keys OK, startup checks
passed, all 8 existing payments count as checked, the real data folder unchanged. One cash shift is still open
there; it goes into that person's first hand-over.

## Verification
- Money check suite (7 tests: the full hand-over and check, the admin's own money, who may do what, payments from
  before, the database rules, order and payment states, dashboard and reports); cash shifts, staff report,
  permissions (160 routes), migrations, conventions, payments, checkout, online payment, portal orders, dashboard,
  costs reports and print watch suites all passed. Mutation checks: turning off the admin's self-check, and showing
  the dashboard line to everyone, were both caught.
- Real app (a throwaway test shop, a test cashier and a test Owner/Admin): hand-over, the waiting state, cash
  refused and MoMo accepted after it, "Paid – awaiting admin check" on the order; the dashboard line, the Money
  check page, a check with a GH₵1 shortfall (note required), Hand over for them, Day accepted, the staff report and
  the Reports page line.

## Still to check
- The first real hand-over and check at the shop (the open shift from before the update goes into it).
