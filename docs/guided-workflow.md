# Guided order workflow: stages, Paid, Complete and the ready SMS (0.3.0)

PrintFlow **0.3.0** shows each order as five stages with one main button,
takes the exact balance with one tap, completes an order only when it is
printed and paid, and helps staff tell the customer that it is ready.

**No database change.** 0.3.0 has no new migration (the database stays at
0014), so upgrading from 0.2.0 does not migrate anything.

Native printing (the Windows print dialog filled in with the customer's
settings) is not in this release: it waits for the test on the shop's real
printers. Printing still uses the 0.2.0 checklist.

## The five stages

At the top of every order: the order code, the customer's name, and a bar
**Accept → Review → Print → Checkout → Complete**. The stage is worked out
from the order's records each time (never stored), so it always matches them.

| Stage | When | Main button |
|-------|------|-------------|
| Accept | A phone order nobody has accepted yet | **Accept order** |
| Review | Accepted (counter orders start here; Accept shows "Desk order") | **Start work** |
| Print | In progress and a file is not printed yet ("N of M") | **Print next file** |
| Checkout | Everything printed, balance still due | **Paid** (cashier) |
| Complete | Everything printed and fully paid | **Complete order** |

- An order with no files skips Print ("Nothing to print").
- A file counts as printed once someone confirms "Printed". Removed files,
  and files on a removed line, do not count.
- Click a finished stage (✓) to look back at it, read-only.
- Moving back (with a reason) and Cancel are under **More actions**.
- The other panels (lines, price, payments, documents, history) are below,
  unchanged.

## Checkout: Paid

The cashier chooses Cash, Mobile Money or Bank transfer, ticks
**"I have received GH₵… from the customer"**, and taps **Paid**. This
records exactly the balance on the screen.

- If the balance changed in the meantime (someone else took a payment),
  nothing is recorded and the screen shows the new balance.
- A double tap records one payment, not two.
- Part payments, and cash with change, use **Enter a different amount**
  (the Payments panel below).
- Operators see "Waiting for the cashier to take payment", never amounts.

## Complete: printed and fully paid

**Complete order** marks the order Ready for pickup and updates the
customer's tracking page. The backend refuses it unless:

- every file is printed, and
- the order is priced, and
- the balance is GH₵0.00.

This applies to counter and phone orders alike (owner's decision). **An
order with any balance can no longer be completed or collected**: take the
payment first.

## Telling the customer (SMS from the shop phone)

When an order is ready, the cashier sees **Tell the customer**:

1. The customer's phone number and a ready-made message:
   "Hello {name}, your order {number} is ready for pickup. Thank you."
2. **Copy message**, then send it from the shop phone.
3. **I sent the SMS** records it: the order then shows "Customer told by SMS
   on … by …".

- PrintFlow sends nothing itself and needs no internet.
- It can be recorded once each time the order becomes ready (a reprint that
  goes back to In progress needs a new message).
- Orders without a phone number (most walk-ins) say to tell the customer in
  person. Operators never see phone numbers; they see "The front desk tells
  the customer".
- The record is kept in the audit log (`orders.customer_notified`, method
  only), never the phone number or the message text.

## The customer's tracking page

Five steps above the status sentence: **Received, Accepted, Printing
("N of M files printed"), Paid, Ready for pickup**. No staff names, reasons
or extra amounts are shown.

## Upgrading the shop PC from 0.2.0

1. Close PrintFlow. Copy `%LOCALAPPDATA%\com.printflow.app` to a USB drive.
2. Run `PrintFlow_0.3.0_x64-setup.exe` and install into the same folder as
   0.2.0.
3. Start PrintFlow. There is no migration: the database stays at 0014.
4. The portal firewall rule names the installed `printflow-backend.exe`; if
   phones cannot reach the portal after upgrading, check the rule again
   ([portal-network-checklist.md](portal-network-checklist.md)).

## Verification

Automated: the backend test suite (stage rules, Paid and the balance check,
the Complete rule, the SMS record and who may use it), the TypeScript check
and production build, and browser smoke tests of the stages, Paid (including
a double tap), Complete, the SMS card and the tracking page, on a throwaway
database.

Still to check on the shop PC: one phone order end to end (Accept → Print →
Paid → Complete order → Copy message → I sent the SMS), in particular that
**Copy message** copies in the installed app.
