# Phase 12: phone orders, payment choice and confirmed printing

Phase 12 turns the customer upload portal (Phase 7) into real ordering from a
phone on the shop's Wi-Fi, and makes printing follow exactly what was ordered.
It adds migrations **0013** and **0014**. PrintFlow version **0.2.0** is the
first installer that contains them.

The network setup the portal needs (Wi-Fi, firewall, router) is in
[portal-network-checklist.md](portal-network-checklist.md).

## What the customer does

1. Scans the QR code at the counter (same Wi-Fi as the shop PC) and types a
   name and phone number.
2. Uploads PDF files or photos (JPEG, PNG). Word, Excel and other files are
   refused before anything is received: they are handed in at the counter.
3. Chooses, for each file: black and white or colour, single- or
   double-sided, copies, and lamination (if the Owner offers it). Paper is
   always A4 standard paper.
4. Sees the price, worked out by the backend from the current published
   price list (A4 black and white GHS 0.50 and colour GHS 2.00 per printed
   side; lamination GHS 5.00 once per file; these are the shop's prices in
   the price list, not fixed in the code).
5. Sends the order. The backend prices it again; if anything changed, nothing
   is sent and the customer confirms the new price first.
6. Follows the order on the tracking page: the total in large print, then
   **Cash** or **MoMo**, "payment in process", and **Paid** once staff have
   recorded the payment.

Limits: 20 files and 500 MB per request, 5 new requests per phone (network
address) per hour, at most 50 phone orders waiting to be accepted, and a
request not sent within 2 hours expires (its files are deleted).

## What staff do

- **Phone orders** (Customer portal → Phone orders) lists the orders sent
  from phones. A sent order is a real walk-in order in the customer's name,
  status Received, marked "from the customer's phone". No customer record is
  created; staff may link the order to an existing customer.
- **Accept** before work starts: a phone order cannot move to In progress
  until someone accepts it. Accepting records who and when (order history and
  audit log). There is no extra status.
- The order page shows the name and phone the customer typed, the payment
  choice, and a **From** filter on the Orders list (phone / counter / to
  accept). Operators never see phone numbers or prices.
- **Payments** are recorded by cashiers or the Owner/Admin with the normal
  payment screen; for MoMo, staff check that the money arrived on the shop's
  number first. PrintFlow has no MoMo connection.

## Owner settings (Customer portal → Ordering and payments)

- The **printing service** customers order (it must have an A4 size and a
  standard paper stock) and, optionally, the **lamination** extra.
- The shop's **MoMo number and name**. Empty: MoMo is not offered.
- **Taxes are off at Faya Consult.** A price list containing a tax cannot be
  published, and the portal refuses to price orders from an older list that
  has one.

## Printing what was ordered (M5)

- Every file is linked to the **order line** it is printed for. Staff choose
  the line under **For line** before adding files; a phone order's files are
  linked to the line made from each file automatically. Files uploaded before
  0.2.0 show **Not linked**: staff choose their line. Nothing is guessed.
- **Print** first shows a checklist: paper, colour, sides and copies from the
  line. Staff tick each one after setting the printer, and choose anything
  the line does not record (for example sides on an unpriced line).
  **Prepare print** is only possible when everything is ticked.
- The confirmed settings and the time are saved on the print attempt and can
  never change. Every reprint asks again. A file whose line was removed
  cannot be printed until it is linked to another line.
- **Lamination** (and other extras) is shown as a manual job, never as a
  printer setting, with a reminder after "Confirm printed".
- PrintFlow cannot see or set the Windows printer: the record says that staff
  checked, not what the printer did. Nothing is ever printed automatically.

## Database changes

| Migration | What it adds |
|-----------|--------------|
| 0013 | `orders.source` (desk or portal), acceptance stamp, payment choice; order event `accepted`; portal status `ordered`; `print_attempts.requested_settings` and `settings_confirmed_at`. |
| 0014 | `documents.order_line_id`; triggers: a link only to an active line of the **same order**, a link is never cleared, a removed file's link never changes; confirmed print settings never change. |

Both run automatically at startup after a verified backup in
`%LOCALAPPDATA%\com.printflow.app\backups\pre-migration`. If a migration fails
it is rolled back and the backup is kept. 0013 is frozen: later schema changes
use new migrations. Downgrades refuse once phone orders or linked files exist;
the way back is restoring the pre-migration backup.

## Security and privacy

- The portal is a separate small server bound to **one** address (the PC's
  Wi-Fi address, default port 8380), never `0.0.0.0` and never the employee
  API. It contains no staff routes. The employee API stays on `127.0.0.1`.
- The portal address includes a random access key (in the QR code); a
  customer's tracking link uses a private token of which only a fingerprint
  is stored.
- Plain HTTP on the shop's password-protected Wi-Fi (owner's decision).
- Customer names, phone numbers and file names are never written to logs or
  the audit log.

## Upgrading the shop PC from 0.1.0

1. Close PrintFlow. Copy `%LOCALAPPDATA%\com.printflow.app` to a USB drive.
2. Run `PrintFlow_0.2.0_x64-setup.exe` and install into the same folder as
   0.1.0 (it replaces it; the installer does not touch the data folder).
3. Start PrintFlow. The first start migrates the database to 0014 after its
   own verified backup.
4. Follow the network checklist: the firewall rule names the installed
   `printflow-backend.exe`.

## Verification

Automated: the backend test suite (portal ordering, pricing, acceptance,
payments, order-line links, print confirmation, migrations and triggers), the
TypeScript check and production build, and browser smoke tests of the staff
screens. The migrations were rehearsed on copies of the shop's database.

Still to be done on the shop PC with the installed 0.2.0 (see the acceptance
list in the network checklist): a phone order from a customer's phone, its
acceptance and payment, and printing a linked file and a laminated phone
order on the real printer through the checklist.
