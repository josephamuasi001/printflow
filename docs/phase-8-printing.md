# PrintFlow Phase 8: Windows printing

Printing is always an explicit staff action. Opening an order, uploading a
file, preparing a document, and loading the queue never starts a print job.

## What can be printed

Only a ready document with a separately stored prepared PDF is eligible.
Phase 8 prepares an unchanged copy of each uploaded PDF as well as the PDFs
made from images and text. The backend verifies the prepared copy's size and
SHA-256 immediately before serving the bytes for handoff. A failed integrity
check blocks the handoff and is audited. Uploaded originals remain unchanged
and are never passed to the print dialog.

The existing Phase 7 prepared-file download also now requires that separate
prepared copy. Migration `0010` requeues existing PDFs that had no such copy.

## Windows handoff and status

The Print button opens a prepared-PDF preview. A second explicit action opens
the WebView2 Windows print dialog, where staff select a printer and confirm.
PrintFlow monitors local and connected Windows queues for the unique print
attempt title. If a matching job is seen, its printer and submission time are
recorded as **Submitted**. If it is not seen, staff check the Windows queue
and explicitly record whether it was submitted, cancelled, or failed.

**Submitted is not Printed.** Staff must separately confirm that pages came
out successfully. A failed or cancelled attempt is retained; pressing Print
again creates a new history record without uploading the document again.
Print outcomes are `pending` (handoff in progress), `submitted`, `printed`,
`cancelled`, and `failed`.

## Permission boundary

All roles have `printing.run`. The backend enforces it on queue, handoff, and
outcome routes. Cashiers do not gain `documents.manage` or
`print_queue.manage`; they can print and see documents for orders they can
already view. Operators continue to see open orders only.

## Manual Windows check

1. Open a prepared document from Documents or Print queue and choose **Print**.
2. Choose **Open Windows print dialog**, select the intended physical printer,
   and confirm in Windows.
3. Check that the job appears as **Submitted** (or inspect the Windows queue
   and record the result if PrintFlow could not match it).
4. Confirm **Printed** only after pages come out. Otherwise record Cancelled
   or Failed with a reason, then retry with a new attempt if needed.
