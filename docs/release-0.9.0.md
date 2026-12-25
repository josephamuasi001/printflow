# PrintFlow 0.9.0: the V-series (outside prints)

The owner's request: nobody can print outside PrintFlow without it being noted. PrintFlow watches every print queue
on the PC and records each print that did not come from PrintFlow, with its file name, pages, copies, colour,
paper, printer, Windows user, who was signed in to PrintFlow, and an estimated price. The owner's decisions: start
with Windows, Owner/Admin only, an unknown colour is priced as colour (nothing is under-counted).

## What's new since 0.8.0
- **V1, the watch:** spooler change notifications on every real printer queue (virtual printers such as Microsoft
  Print to PDF, OneNote, Fax and XPS are left out). PrintFlow's own jobs (`PrintFlow-<attempt id>`) are matched to
  their print attempt once; everything else is an outside print. Records are append-only (database triggers).
- **V2, real colour:** the job's print settings, then the printer driver's PrintTicket, then the spooled pages
  themselves (EMF / XPS). If none says, the colour is "not known" and priced as colour.
- **V3, always watching:** PrintFlow starts with Windows (hidden, beside the clock), closing the window hides it,
  only one PrintFlow runs per shop folder. A heartbeat records the times nobody was watching. A one-time
  administrator setup turns on Windows' print log (100 MB), real document names in it, and "keep printed
  documents" on this PC's real printers; PrintFlow catches up from Windows' log (entry 307) and records the log
  being turned off or cleared, "keep printed documents" turned off, and the print service not answering.
- **V4, the Owner/Admin screen:** Business → **Outside prints**: status, **Set up Windows**, recent days, a day's
  prints with totals and gaps, once-only explanations (shop use, test page, part of an order, other; audited
  without file names or notes). Dashboard warning and an Outside prints column in the staff report.
  New permissions `print_watch.view` and `print_watch.explain` (Owner/Admin).

## Database
- **0020** adds `watched_prints`, `outside_print_explanations` and `print_watch_events` (new tables only; no table is
  changed). Triggers refuse changes and deletions, and explanations of anything but outside prints.

Rehearsed again for this release on a read-only snapshot of the real shop database (backup API, `mode=ro`): it was
already at 0020 (a development run against the real folder had applied it); row counts and order rows unchanged,
older triggers identical, integrity and foreign keys OK, startup checks passed. 0018 → 0020 was rehearsed in V1.

## Verification
- Print watch suites: watch (13), colour (12), guard (15), review (7); related permissions, dashboard and staff
  report suites: 66 passed together. Desktop: 14 Rust tests (single instance, start with Windows, quoting).
- Real Windows: a real print job seen in the real queue (V1); the real backend's guard and the V4 routes; the dev
  app's close-to-tray, second start, hidden start and the recorded gap (V3); the Outside prints page, its
  explanations, the dashboard warning and the staff report driven in the real app (V4).
- **The administrator setup, for real** (run by the owner on the development PC): the print log turned on at
  100 MB, the document-names policy set, and a real print logged with its real file name right away (no restart
  needed); PrintFlow read the entry correctly and left it out because it went to Microsoft Print to PDF.

## Still to check
- A real physical printer: an outside print from Notepad should appear on Outside prints within about a minute;
  colour read from a real printer driver's spool (EMF spool reading is tested only with a built file).
- Removing kept jobs on a real printer after recording; the start-with-Windows entry on an installed copy.
- Two PCs: only prints that pass through this PC's queues are seen (a printer shared from this PC is fine).
